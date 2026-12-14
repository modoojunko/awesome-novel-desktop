"""c-agent-sse-stall-selfheal：SSE 心跳泵时序钉。

心跳泵＝_stream_chat 的队列消费循环：事件静默超过 _SSE_HEARTBEAT_SECONDS 即
下发 `: ping` 注释行（SSE 规范内、不进业务事件流、不落库）。钉三件事：
1. 空闲即心跳；2. 业务事件原样透传（_sse 序列化）；3. 停车静默期 ping 夹在
permission_required 与 gate_result 之间（客户端停滞检测不误判合法静默）。
"""

import asyncio  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402

os.environ.setdefault(
    "DATABASE_URL",
    f"sqlite+aiosqlite:///{tempfile.NamedTemporaryFile(suffix='_hb.db', delete=False).name}",
)  # noqa: SIM115
os.environ.setdefault("DATA_ROOT", tempfile.mkdtemp(prefix="ai-novel-hb-"))

import pytest  # noqa: E402

from assistant import router as router_mod  # noqa: E402


def _drain(q: asyncio.Queue, stop: dict, lines: list[str]) -> asyncio.Task:
    async def _consume():
        async for line in router_mod._heartbeat_sse(q, stop):
            lines.append(line)

    return asyncio.create_task(_consume())


@pytest.mark.asyncio
async def test_ping_when_queue_idle(monkeypatch):
    monkeypatch.setattr(router_mod, "_SSE_HEARTBEAT_SECONDS", 0.05)
    q: asyncio.Queue = asyncio.Queue()
    stop = {"__stop__": True}
    lines: list[str] = []
    task = _drain(q, stop, lines)
    await asyncio.sleep(0.2)  # ≈4 个心跳窗
    q.put_nowait(stop)
    await asyncio.wait_for(task, timeout=2)
    pings = [x for x in lines if x == ": ping\n\n"]
    assert len(pings) >= 2, lines


@pytest.mark.asyncio
async def test_event_lines_pass_through(monkeypatch):
    monkeypatch.setattr(router_mod, "_SSE_HEARTBEAT_SECONDS", 0.05)
    q: asyncio.Queue = asyncio.Queue()
    stop = {"__stop__": True}
    lines: list[str] = []
    task = _drain(q, stop, lines)
    q.put_nowait({"type": "run_start", "runId": "r1"})
    await asyncio.sleep(0.15)
    q.put_nowait(stop)
    await asyncio.wait_for(task, timeout=2)
    data_lines = [x for x in lines if x.startswith("data: ")]
    assert data_lines, lines
    assert '"type": "run_start"' in data_lines[0]
    assert ": ping\n\n" in lines  # 事件之后静默同样出心跳


@pytest.mark.asyncio
async def test_ping_between_permission_and_gate_result(monkeypatch):
    """停车静默期：permission_required 与 gate_result 之间夹 ping（不误判依据）。"""
    monkeypatch.setattr(router_mod, "_SSE_HEARTBEAT_SECONDS", 0.05)
    q: asyncio.Queue = asyncio.Queue()
    stop = {"__stop__": True}
    lines: list[str] = []
    task = _drain(q, stop, lines)
    q.put_nowait({"type": "permission_required", "gateId": "g1"})
    await asyncio.sleep(0.2)  # 模拟停车静默
    q.put_nowait({"type": "gate_result", "gateId": "g1", "approved": False})
    q.put_nowait(stop)
    await asyncio.wait_for(task, timeout=2)
    idx_perm = next(i for i, x in enumerate(lines) if '"permission_required"' in x)
    idx_gate = next(i for i, x in enumerate(lines) if '"gate_result"' in x)
    assert idx_gate > idx_perm
    assert any(lines[i] == ": ping\n\n" for i in range(idx_perm + 1, idx_gate)), lines
