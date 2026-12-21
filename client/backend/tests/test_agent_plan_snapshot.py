"""c-agent-runtime-sqlite 2.6：计划快照只读、不驱动旧 run。

覆盖：
- 新 runtime 的 ``update_plan`` → ``assistant.plan`` 事件 / 终态消息 payload /
  ``agent_artifacts(kind='plan_snapshot')``：运行中即可经 snapshot 读到，终态
  计划项 active 降为 pending（失败为 failed），done 原样保留；
- 同一计划多次更新只更新同一 artifact（幂等）；新 run 有独立新 plan id /
  新 artifact，旧快照不被覆盖；
- 进程重启（startup_cleanup）：run → interrupted、快照仍在且未完成项仍未完成、
  待处理队列 held、worker 不自动启动新 run、resume_waiting 不可恢复旧 run；
- 无旧计划续跑命令；所有已登记 command 都不能凭旧 plan/artifact id 创建 run；
  只有普通 ``submit_input`` 新消息才能开新 run。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import ai_client as ai_client_mod
import models  # noqa: F401 —— 注册 Base.metadata 全部表
from assistant import agent_command_service as cmd
from assistant import agent_plan_snapshot as plan_snapshot
from assistant import agent_repository as repo
from assistant import agent_snapshot_service as snapshot
from assistant import agent_startup_service as startup
from assistant.agent_loop_executor import AgentLoopExecutor
from assistant.agent_worker import AgentWorker
from db import Base
from models.agent_runtime import (
    AgentArtifact,
    AgentCommand,
    AgentEvent,
    AgentInbox,
    AgentMessage,
    AgentRun,
)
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


def _run(tmp_path, scenario, name="agent_plan_snapshot.db"):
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


def _t(second: float) -> datetime:
    return datetime(2026, 1, 1, 12, 0) + timedelta(seconds=second)


async def _seed_novel(factory, tmp_path) -> None:
    async with factory() as db:
        db.add(
            Novel(
                id="n1",
                user_id="u1",
                name="测试书",
                slug="plan-snapshot-book",
                root_path=str(tmp_path / "novel"),
            )
        )
        await db.commit()


async def _submit(
    factory,
    text: str,
    *,
    command_id: str,
    now: datetime | None = None,
) -> dict:
    async with factory() as db:
        receipt = await cmd.dispatch_command(
            db,
            command_id=command_id,
            user_id="u1",
            command_type="submit_input",
            payload={
                "novel_id": "n1",
                "thread_key": "ch:prose",
                "text": text,
                "snapshot": {"page": "write"},
            },
            now=now or _t(1),
        )
        await db.commit()
        return dict(receipt.result)


def _worker(factory, executor) -> AgentWorker:
    return AgentWorker(
        session_factory=factory,
        executor=executor,
        worker_id="plan-worker",
        lease_ttl=30,
        heartbeat_interval=5,
    )


def _tc(call_id: str, name: str, args: dict) -> dict:
    return {
        "id": call_id,
        "name": name,
        "arguments": args,
        "args_raw": json.dumps(args, ensure_ascii=False),
    }


def _patch_client(monkeypatch, client) -> None:
    async def _get(_novel_id, *, api_config_id=None, model=None):
        return client

    monkeypatch.setattr(ai_client_mod, "get_ai_client_for_novel", _get)


class _PlanNativeClient:
    """脚本化 native 客户端：每轮 = (正文, [tool_calls])。"""

    def __init__(self, turns: list[tuple[str, list[dict]]], *, on_call=None):
        self.turns = list(turns)
        self.on_call = on_call
        self.calls: list[dict] = []

    def supports_native_tools(self) -> bool:
        return True

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        index = len(self.calls)
        self.calls.append(dict(kwargs))
        if self.on_call is not None:
            await self.on_call(index)
        text, calls = self.turns.pop(0) if self.turns else ("好了。", [])
        yield StreamEvent(thinking="嗯")
        if calls:
            yield StreamEvent(tool_calls=calls)
        yield StreamEvent(text=text, is_done=True, tokens=10, tokens_in=20)

    async def chat(self, **kwargs):
        self.calls.append({"compact": kwargs})
        return "压缩摘要"


class _BlockingPlanClient:
    """第一轮调用 update_plan，第二轮卡住模拟进程在两步之间硬中断。"""

    def __init__(self):
        self.calls = 0
        self.blocked = asyncio.Event()
        self.release = asyncio.Event()

    def supports_native_tools(self) -> bool:
        return True

    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        self.calls += 1
        if self.calls == 1:
            yield StreamEvent(thinking="嗯")
            yield StreamEvent(
                tool_calls=[
                    _tc(
                        "block-call",
                        "update_plan",
                        {
                            "items": [
                                {"id": "a", "title": "已做的", "status": "done"},
                                {"id": "b", "title": "做到一半", "status": "active"},
                            ]
                        },
                    )
                ]
            )
            yield StreamEvent(text="先做第一件。", is_done=True, tokens=10, tokens_in=20)
            return
        self.blocked.set()
        await self.release.wait()
        yield StreamEvent(text="不应该自动继续。", is_done=True)

    async def chat(self, **kwargs):
        return "压缩摘要"


# ── 读取助手 ─────────────────────────────────────────────────────────


async def _read_snapshot(factory) -> dict:
    async with factory() as db:
        result = await snapshot.get_thread_snapshot(
            db,
            user_id="u1",
            novel_id="n1",
            thread_key="ch:prose",
            message_limit=100,
        )
        assert result.snapshot_required is False
        assert result.snapshot is not None
        return result.snapshot


def _plans(snap: dict) -> list[dict]:
    return [row for row in snap["artifacts"] if row["kind"] == "plan_snapshot"]


async def _all_messages(factory) -> list[AgentMessage]:
    async with factory() as db:
        return list(
            (
                await db.scalars(
                    select(AgentMessage).order_by(AgentMessage.seq, AgentMessage.id)
                )
            ).all()
        )


async def _all_events(factory) -> list[AgentEvent]:
    async with factory() as db:
        return list(
            (await db.scalars(select(AgentEvent).order_by(AgentEvent.id))).all()
        )


async def _all_runs(factory) -> list[AgentRun]:
    async with factory() as db:
        return list(
            (await db.scalars(select(AgentRun).order_by(AgentRun.started_at))).all()
        )


async def _count(factory, model) -> int:
    async with factory() as db:
        return len(list((await db.scalars(select(model))).all()))


# ── 1) 运行中/终态 snapshot 均可读；计划只读；终态 active 降级 ─────────


async def _runtime_plan_snapshot_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "做两件事", command_id="plan-read-1")
    during: dict = {}

    async def _on_call(index: int) -> None:
        if index == 1:
            # 第二个模型请求前：run 仍在执行，计划快照必须已可读。
            during["snapshot"] = await _read_snapshot(factory)

    client = _PlanNativeClient(
        [
            (
                "先列计划。",
                [
                    _tc(
                        "plan-call-1",
                        "update_plan",
                        {
                            "items": [
                                {"id": "a", "title": "第一件", "status": "done"},
                                {"id": "b", "title": "第二件", "status": "active"},
                            ]
                        },
                    )
                ],
            ),
            ("好了。", []),
        ],
        on_call=_on_call,
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor())
    records = await w.run_until_idle()
    assert [record.status for record in records] == ["completed"]

    # 运行中：同一读事务 snapshot 的 artifacts 已包含只读 plan_snapshot，
    # active 项还显示在做（执行中），不是终态。
    mid = during["snapshot"]
    assert mid["active_run"] is not None
    mid_plans = _plans(mid)
    assert len(mid_plans) == 1
    mid_plan = mid_plans[0]
    assert mid_plan["status"] == "read_only"
    assert mid_plan["origin"] == "runtime"
    assert mid_plan["adopted_at"] is None
    assert mid_plan["run_id"] == mid["active_run"]["id"]
    assert mid_plan["session_id"] == mid["session"]["id"]
    plan_id = mid_plan["payload"]["plan"]["id"]
    assert plan_id and mid_plan["target_key"] == plan_id
    assert [item["status"] for item in mid_plan["payload"]["plan"]["items"]] == [
        "done",
        "active",
    ]

    # 终态（completed）：同一个 artifact 原地收口，active → pending，done 保留。
    snap = await _read_snapshot(factory)
    assert snap["active_run"] is None
    plans = _plans(snap)
    assert len(plans) == 1
    assert plans[0]["id"] == mid_plan["id"]
    assert [item["status"] for item in plans[0]["payload"]["plan"]["items"]] == [
        "done",
        "pending",
    ]
    assert plans[0]["status"] == "read_only"
    assert plans[0]["adopted_at"] is None

    # 终态消息 payload 也带最终计划（规格允许 artifact 或消息 payload；两者一致）。
    messages = await _all_messages(factory)
    finals = [
        m for m in messages if m.role == "assistant" and m.kind == "text"
    ]
    assert finals
    assert plans[0]["message_id"] == finals[-1].id
    final_payload = json.loads(finals[-1].payload_json)
    assert final_payload["plan"]["id"] == plan_id
    assert [item["status"] for item in final_payload["plan"]["items"]] == [
        "done",
        "pending",
    ]
    # 实时事件仍有 assistant.plan（前端流式卡用），没有新的计划类型。
    events = await _all_events(factory)
    plan_events = [e for e in events if e.type == "assistant.plan"]
    assert plan_events
    assert all(json.loads(e.payload_json)["plan"]["id"] == plan_id for e in plan_events)

    # 重复只读不产生任何 run / artifact / 执行。
    before_runs = await _count(factory, AgentRun)
    before_artifacts = await _count(factory, AgentArtifact)
    for _ in range(3):
        again = await _read_snapshot(factory)
        assert [a["id"] for a in _plans(again)] == [mid_plan["id"]]
    assert await _count(factory, AgentRun) == before_runs
    assert await _count(factory, AgentArtifact) == before_artifacts
    assert len(client.calls) == 2


def test_runtime_plan_snapshot_is_readable_during_and_after_run(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _runtime_plan_snapshot_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 2) 同 plan 更新幂等；新 run 独立计划、旧快照不被覆盖 ──────────────


async def _plan_update_and_new_run_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "第一轮", command_id="plan-2-1")
    client = _PlanNativeClient(
        [
            (
                "先列计划。",
                [
                    _tc(
                        "plan-call-a",
                        "update_plan",
                        {
                            "items": [
                                {"id": "a", "title": "甲", "status": "pending"},
                                {"id": "b", "title": "乙", "status": "pending"},
                            ]
                        },
                    )
                ],
            ),
            (
                "甲做完了。",
                [
                    _tc(
                        "plan-call-b",
                        "update_plan",
                        {
                            "items": [
                                {"id": "a", "title": "甲", "status": "done"}
                            ]
                        },
                    )
                ],
            ),
            ("好了。", []),
        ]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor())
    records = await w.run_until_idle()
    assert [record.status for record in records] == ["completed"]

    snap = await _read_snapshot(factory)
    plans = _plans(snap)
    assert len(plans) == 1  # 同一 plan 两次 update 只建一行
    old = plans[0]
    old_id = old["id"]
    old_plan_id = old["target_key"]
    old_payload = old["payload"]
    old_run_id = old["run_id"]
    assert old_plan_id
    assert [item["status"] for item in old_payload["plan"]["items"]] == [
        "done",
        "pending",
    ]
    assert len(await _all_runs(factory)) == 1

    # 只有普通 submit_input 新消息才会产生第二个 run（下一轮）。
    await _submit(factory, "第二轮", command_id="plan-2-2", now=_t(50))
    client2 = _PlanNativeClient(
        [
            (
                "新任务用新计划。",
                [
                    _tc(
                        "plan-call-c",
                        "update_plan",
                        {"items": [{"title": "全新事项", "status": "pending"}]},
                    )
                ],
            ),
            ("好了。", []),
        ]
    )
    _patch_client(monkeypatch, client2)
    records = await w.run_until_idle()
    assert [record.status for record in records] == ["completed"]

    snap2 = await _read_snapshot(factory)
    plans2 = _plans(snap2)
    assert len(plans2) == 2
    by_id = {row["id"]: row for row in plans2}
    new = next(row for row in plans2 if row["id"] != old_id)
    assert new["target_key"] != old_plan_id
    assert new["run_id"] != old_run_id
    assert new["payload"]["plan"]["id"] == new["target_key"]
    # 新 run 的 scratch 为空：默认 merge 也不会带上旧 run 的 done/pending 状态。
    assert [item["title"] for item in new["payload"]["plan"]["items"]] == [
        "全新事项"
    ]
    assert [item["status"] for item in new["payload"]["plan"]["items"]] == [
        "pending"
    ]
    # 旧快照原样保留（不覆盖、不改 run 归属、不改创建时间）。
    assert by_id[old_id]["payload"] == old_payload
    assert by_id[old_id]["run_id"] == old_run_id
    assert by_id[old_id]["created_at"] == old["created_at"]
    assert len(await _all_runs(factory)) == 2


def test_plan_updates_are_idempotent_and_new_run_gets_independent_plan(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _plan_update_and_new_run_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 3) 重启：只收口 run、保留计划快照，不自动启动/恢复 ─────────────────


async def _restart_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "做一半就重启", command_id="plan-3-1")
    # 第二条普通新消息在 run 执行中排队；重启后应 held，不自动跑。
    await _submit(factory, "排队等着的下一条", command_id="plan-3-2", now=_t(2))

    client = _BlockingPlanClient()
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor())
    claimed = await w.claim_due()
    assert len(claimed) == 1
    run_id = claimed[0].run_id
    task = asyncio.create_task(w.execute_claimed(claimed[0]))
    try:
        await asyncio.wait_for(client.blocked.wait(), timeout=5)
        mid = await _read_snapshot(factory)
        assert mid["active_run"]["id"] == run_id
        mid_plans = _plans(mid)
        assert len(mid_plans) == 1
        plan_artifact_id = mid_plans[0]["id"]
        assert [i["status"] for i in mid_plans[0]["payload"]["plan"]["items"]] == [
            "done",
            "active",
        ]

        # 进程重启清理：run interrupted；快照仍在，active 必须变成未完成；
        # 待处理 inbox 全部 held_after_restart。
        async with factory() as db:
            result = await startup.startup_cleanup(
                db, user_id="u1", now=_t(1000)
            )
            await db.commit()
        assert result.run_ids == (run_id,)
        assert await _count(factory, AgentRun) == 1
    finally:
        # 模拟旧进程真的消失（卡住的调用被取消）；此后不能让旧 executor 再写。
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async with factory() as db:
        run = await db.get(AgentRun, run_id)
        assert run is not None and run.status == "interrupted"
        assert run.status_reason == "app_restart"
        inbox_rows = list(
            (await db.scalars(select(AgentInbox).order_by(AgentInbox.position))).all()
        )
        held = [row for row in inbox_rows if row.status == "held_after_restart"]
        assert len(held) == 1
        assert held[0].status_reason == "app_restart"

    after = await _read_snapshot(factory)
    assert after["active_run"] is None
    after_plans = _plans(after)
    assert len(after_plans) == 1
    assert after_plans[0]["id"] == plan_artifact_id
    assert [i["status"] for i in after_plans[0]["payload"]["plan"]["items"]] == [
        "done",
        "pending",
    ]
    assert after_plans[0]["status"] == "read_only"
    assert after_plans[0]["run_id"] == run_id

    # 重复启动清理幂等：不会再次改计划快照、不会凭空恢复 run。
    async with factory() as db:
        again = await startup.startup_cleanup(db, user_id="u1", now=_t(1001))
        await db.commit()
    assert again.changed is False
    after_again = await _read_snapshot(factory)
    assert [i["status"] for i in _plans(after_again)[0]["payload"]["plan"]["items"]] == [
        "done",
        "pending",
    ]

    # 新一步/新 worker 不自动跑 held 的旧队列，也不恢复 interrupted run。
    w2 = _worker(factory, AgentLoopExecutor())
    records = await w2.run_until_idle()
    assert records == []
    assert await _count(factory, AgentRun) == 1
    assert await w2.resume_waiting(run_id) is None
    assert await _count(factory, AgentRun) == 1

    # 只读 snapshot 再读多次也不触发任何 run。
    for _ in range(2):
        reread = await _read_snapshot(factory)
        assert [i["status"] for i in _plans(reread)[0]["payload"]["plan"]["items"]] == [
            "done",
            "pending",
        ]
    assert await _count(factory, AgentRun) == 1
    assert client.calls == 2  # 第一轮 + 卡住的第二轮；重启后没有第三次模型调用


def test_restart_keeps_readonly_plan_snapshot_without_resuming_run(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _restart_scenario(factory, tmp_path, monkeypatch),
    )


# ── 4) 无旧计划续跑命令；所有 command 都不能凭 plan/artifact id 开 run ──


async def _no_plan_resume_commands_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "做两件", command_id="plan-4-1")
    client = _PlanNativeClient(
        [
            (
                "列计划。",
                [
                    _tc(
                        "plan-call-4",
                        "update_plan",
                        {"items": [{"title": "没做完的事", "status": "pending"}]},
                    )
                ],
            ),
            ("好了。", []),
        ]
    )
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor())
    records = await w.run_until_idle()
    assert [record.status for record in records] == ["completed"]

    snap = await _read_snapshot(factory)
    plan = _plans(snap)[0]
    plan_id = plan["target_key"]
    artifact_id = plan["id"]
    session_id = snap["session"]["id"]
    runs_before = await _count(factory, AgentRun)
    commands_before = await _count(factory, AgentCommand)
    inbox_before = await _count(factory, AgentInbox)
    messages_before = await _count(factory, AgentMessage)
    artifacts_before = await _count(factory, AgentArtifact)

    # 命令矩阵里没有任何 plan/续跑命令（只有普通 submit_input 能建 run）。
    specs = cmd.list_command_specs()
    names = {spec["command_type"] for spec in specs}
    assert "plan_resume" not in names
    assert "resume_plan" not in names
    assert "continue_plan" not in names
    assert not any("plan" in name for name in names)

    # 未知的“续跑旧计划”类型一律 UnknownType，且不写命令/run。
    for index, name in enumerate(
        ("plan_resume", "resume_plan", "plan.resume", "continue_plan", "plan_continue")
    ):
        with pytest.raises(cmd.CommandUnknownTypeError):
            async with factory() as db:
                await cmd.dispatch_command(
                    db,
                    command_id=f"plan-resume-{index}",
                    user_id="u1",
                    command_type=name,
                    payload={
                        "plan_id": plan_id,
                        "artifact_id": artifact_id,
                        "novel_id": "n1",
                        "thread_key": "ch:prose",
                        "session_id": session_id,
                    },
                    now=_t(20),
                )

    # 所有已登记命令：带旧 plan/artifact id 的载荷一律被拒（字段校验/deferred）。
    payload = {
        "plan_id": plan_id,
        "artifact_id": artifact_id,
        "novel_id": "n1",
        "thread_key": "ch:prose",
        "session_id": session_id,
    }
    rejected = 0
    for index, name in enumerate(sorted(names)):
        with pytest.raises(repo.AgentRepositoryError):
            async with factory() as db:
                await cmd.dispatch_command(
                    db,
                    command_id=f"plan-cmd-{index}-{name}",
                    user_id="u1",
                    command_type=name,
                    payload=payload,
                    now=_t(30),
                )
        rejected += 1
    assert rejected == len(names)

    # 唯一允许 artifact_id 的 adopt_artifact 也不能用旧 plan 快照（只读卡，
    # 不采纳、不写回执/业务行，更不创建 run）。
    with pytest.raises(repo.AgentRepositoryError):
        async with factory() as db:
            await cmd.dispatch_command(
                db,
                command_id="adopt-old-plan",
                user_id="u1",
                command_type="adopt_artifact",
                payload={"artifact_id": artifact_id},
                now=_t(40),
            )
    assert cmd.is_command_deferred("adopt_artifact") is False

    # 全部被拒后状态零变化（无新 run/消息/命令/队列项/快照，旧快照未变）。
    assert await _count(factory, AgentRun) == runs_before
    assert await _count(factory, AgentCommand) == commands_before
    assert await _count(factory, AgentInbox) == inbox_before
    assert await _count(factory, AgentMessage) == messages_before
    assert await _count(factory, AgentArtifact) == artifacts_before

    # 没有已排队的新消息时，新 worker 也不会自动创建 run。
    assert await _worker(factory, AgentLoopExecutor()).run_until_idle() == []
    assert await _count(factory, AgentRun) == runs_before

    # 旧 run 已终态：worker 的恢复入口不认 plan/旧 run id，返回 None。
    old_run = (await _all_runs(factory))[0]
    assert await _worker(factory, AgentLoopExecutor()).resume_waiting(
        old_run.id
    ) is None
    assert await _count(factory, AgentRun) == runs_before

    # 只有普通新消息 submit_input 才会产生新 run（新的计划，不继承旧状态）。
    await _submit(factory, "重新发起：先检查当前进度", command_id="plan-4-2", now=_t(60))
    client2 = _PlanNativeClient([("新计划。", []), ("好了。", [])])
    _patch_client(monkeypatch, client2)
    records = await _worker(factory, AgentLoopExecutor()).run_until_idle()
    assert [record.status for record in records] == ["completed"]
    assert await _count(factory, AgentRun) == runs_before + 1
    # 旧 plan 快照保持不变。
    snap_end = await _read_snapshot(factory)
    old_again = next(row for row in _plans(snap_end) if row["id"] == artifact_id)
    assert old_again["payload"] == plan["payload"]


def test_no_plan_resume_command_and_only_new_message_creates_run(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _no_plan_resume_commands_scenario(
            factory, tmp_path, monkeypatch
        ),
    )


# ── 5) 终态失败半截计划：无正文终态消息也必须保留 artifact ────────────


class _PlanThenErrorClient(_PlanNativeClient):
    async def chat_stream(self, **kwargs):
        from ai_client import StreamEvent

        index = len(self.calls)
        if index == 0:
            self.calls.append(dict(kwargs))
            yield StreamEvent(thinking="嗯")
            yield StreamEvent(
                tool_calls=[
                    _tc(
                        "plan-fail-call",
                        "update_plan",
                        {
                            "items": [
                                {"id": "a", "title": "已做", "status": "done"},
                                {"id": "b", "title": "在做", "status": "active"},
                            ]
                        },
                    )
                ]
            )
            yield StreamEvent(text="", is_done=True, tokens=1, tokens_in=1)
            return
        raise RuntimeError("upstream boom")


async def _failed_plan_scenario(factory, tmp_path, monkeypatch):
    await _seed_novel(factory, tmp_path)
    await _submit(factory, "失败了也要留快照", command_id="plan-5-1")
    client = _PlanThenErrorClient([])
    _patch_client(monkeypatch, client)
    w = _worker(factory, AgentLoopExecutor())
    records = await w.run_until_idle()
    assert [record.status for record in records] == ["failed"]
    snap = await _read_snapshot(factory)
    plans = _plans(snap)
    assert len(plans) == 1
    # 失败终态：active 不能继续显示“在做”，改为未完成（pending），done 不丢。
    assert [i["status"] for i in plans[0]["payload"]["plan"]["items"]] == [
        "done",
        "pending",
    ]
    assert plans[0]["status"] == "read_only"
    # 失败终态消息 payload 与只读 artifact 保留同一份终态计划（active 已转 pending）。
    failed_texts = [
        m
        for m in await _all_messages(factory)
        if m.role == "assistant" and m.kind == "text"
    ]
    assert failed_texts
    terminal_payload = json.loads(failed_texts[-1].payload_json or "{}")
    assert terminal_payload["plan"]["id"] == plans[0]["payload"]["plan"]["id"]
    assert [i["status"] for i in terminal_payload["plan"]["items"]] == [
        "done",
        "pending",
    ]


def test_failed_terminal_keeps_plan_snapshot_and_converts_active_item(
    tmp_path, monkeypatch
):
    _run(
        tmp_path,
        lambda factory: _failed_plan_scenario(factory, tmp_path, monkeypatch),
    )


# ── 6) 纯函数：快照 payload 形状 / 终态降级不改 done ─────────────────


def test_plan_snapshot_helper_terminal_finalize_preserves_done_items():
    plan = {
        "id": "p1",
        "items": [
            {"id": "a", "title": "甲", "status": "done"},
            {"id": "b", "title": "乙", "status": "active"},
            {"id": "c", "title": "丙", "status": "pending"},
        ],
    }
    finalized = plan_snapshot.finalize_plan_for_terminal(plan)
    assert [i["status"] for i in finalized["items"]] == ["done", "pending", "pending"]
    assert plan["items"][1]["status"] == "active"  # 不 mutate 调用方 plan


def test_plan_artifact_ids_separate_runs_and_plans():
    same = plan_snapshot.plan_artifact_id(
        session_id="s1", run_id="r1", plan_id="p1"
    )
    assert same == plan_snapshot.plan_artifact_id(
        session_id="s1", run_id="r1", plan_id="p1"
    )
    assert same != plan_snapshot.plan_artifact_id(
        session_id="s1", run_id="r2", plan_id="p1"
    )
    assert same != plan_snapshot.plan_artifact_id(
        session_id="s1", run_id="r1", plan_id="p2"
    )
