"""生产 lifespan 必须真的启动 v2 agent worker 并先跑启动清理。

回归：模块级测试全绿，但 main.py 从未构造 AgentWorker / 调 startup_cleanup，
生产 submit_input 永远停在 queued。
"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient


class _FakeWorker:
    instances: list[_FakeWorker] = []  # noqa: RUF012

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.worker_id = "fake-agent-worker"
        self.stop_seen = False
        self.__class__.instances.append(self)

    async def run_forever(self, *, stop_event, poll_interval=1.0):
        self.started = True
        await stop_event.wait()
        self.stop_seen = True


def test_lifespan_runs_startup_cleanup_then_starts_worker(monkeypatch):
    import main
    from assistant import agent_loop_executor as executor_mod
    from assistant import agent_startup_service as startup_mod
    from assistant import agent_worker as worker_mod

    _FakeWorker.instances.clear()
    calls: dict[str, object] = {}

    async def fake_startup_cleanup(db, **_kwargs):
        calls["cleanup"] = True
        return SimpleNamespace(
            changed=False,
            run_ids=(),
            approval_ids=(),
            held_item_ids=(),
            closed_message_ids=(),
            closed_attempt_ids=(),
            synthetic_message_ids=(),
            recovered_message_ids=(),
        )

    monkeypatch.setattr(startup_mod, "startup_cleanup", fake_startup_cleanup)
    monkeypatch.setattr(worker_mod, "AgentWorker", _FakeWorker)
    monkeypatch.setattr(executor_mod, "AgentLoopExecutor", lambda *a, **k: object())
    monkeypatch.setenv("AGENT_RUNTIME_BOOTSTRAP", "1")

    with TestClient(main.app) as client:
        assert client.get("/api/health").status_code == 200
        assert calls.get("cleanup") is True
        assert len(_FakeWorker.instances) == 1
        assert getattr(_FakeWorker.instances[0], "started", False) is True
        worker = _FakeWorker.instances[0]
        assert worker.kwargs["session_factory"] is main.async_session

    # lifespan 退出必须叫停 worker 的 stop_event，不能留下悬挂 task。
    assert worker.stop_seen is True
