"""c-wkwebview-sse-sink-probe：双端事件账本观测钉。

12-12 吞流案发时服务侧无账可对是排证盲区。钉三件事：
1. 服务侧账本闸控（SSE_OUT_LEDGER 置 1 才记；不设＝零行零行为）；
2. diagnostic 端点闸控（SSE_DIAG_LEDGER 置 1 才收；不设＝404 静默）；
3. 端点收批次落 sse_client_ledger.log（反向导出通道完整性）。
"""

import asyncio  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402

os.environ.setdefault("DATABASE_URL", f"sqlite+aiosqlite:///{tempfile.NamedTemporaryFile(suffix='_sse_probe.db', delete=False).name}")  # noqa: SIM115
os.environ.setdefault("DATA_ROOT", tempfile.mkdtemp(prefix="ai-novel-sse-probe-"))

from fastapi.testclient import TestClient  # noqa: E402

import auth_local.middleware as _mw  # noqa: E402
import auth_local.service as _service  # noqa: E402
from db import Base, engine  # noqa: E402
from main import app  # noqa: E402

_CFG = os.path.join(os.environ["DATA_ROOT"], "config.json")


async def _setup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


asyncio.run(_setup())

client = TestClient(app)


def _set_session(tier: str = "max"):
    _mw.CONFIG_FILE = _CFG
    _service.CONFIG_FILE = _CFG
    cfg = _service.get_local_config()
    cfg.update({"token": "tok-sseprobe", "username": "sseprobe", "tier": tier})
    _service.save_local_config(cfg)


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    _set_session()
    monkeypatch.delenv("SSE_OUT_LEDGER", raising=False)
    monkeypatch.delenv("SSE_DIAG_LEDGER", raising=False)
    yield
    if os.path.exists(_CFG):
        os.remove(_CFG)
    _mw.CONFIG_FILE = _CFG  # 指回临时路径，防泄漏到其他用例


def _mk_book() -> str:
    r = client.post(
        "/api/novels",
        json={"name": "sse-probe-book", "source": "manual"},
        headers={"Authorization": "Bearer tok-sseprobe"},
    )
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def test_service_side_ledger_gated(caplog):
    """SSE_OUT_LEDGER 不设＝_sse 零记账零行为；置 1＝逐事件一行带指纹。

    注：caplog.set_level 必须显式——logging_setup 只在生产进程把 root 提到
    INFO（logging_setup.py root.setLevel(INFO)），裸测试上下文 effective 30
    （WARNING）会把 _log.info 在 logger 层就滤掉（12-13 实锤 records=[] 假阴）。
    """
    import assistant.router as router_mod

    bid = _mk_book()
    caplog.set_level(logging.INFO, logger="assistant.router")
    # 不设闸：跑一轮命令流（/auth 即时回执，SSE 三事件），账本行应为 0
    with client.stream(
        "POST",
        f"/api/novels/{bid}/assistant/chat",
        json={"message": "/auth", "page": "ch:og", "thread": "ch:og"},
        headers={"Authorization": "Bearer tok-sseprobe"},
    ) as resp:
        assert resp.status_code == 200
        list(resp.iter_lines())
    assert not _ledger_lines(caplog), "闸不设却记账了"
    # 置闸：重跑，账本行>0 且含 type 指纹
    caplog.records.clear()
    router_mod._sse._n = 0
    os.environ["SSE_OUT_LEDGER"] = "1"
    try:
        with client.stream(
            "POST",
            f"/api/novels/{bid}/assistant/chat",
            json={"message": "/auth", "page": "ch:og", "thread": "ch:og"},
            headers={"Authorization": "Bearer tok-sseprobe"},
        ) as resp:
            assert resp.status_code == 200
            list(resp.iter_lines())
        records = _ledger_lines(caplog)
        assert records, "闸置 1 却没记账"
        assert any("type=run_start" in r for r in records)
        assert any("type=run_end" in r for r in records)
        assert any("bytes=" in r for r in records)
        # 逐条与 SSE 实际序列对上：事件序号连续（1..N）
        ns = [int(r.split("n=")[1].split()[0]) for r in records]
        assert ns == list(range(1, len(ns) + 1)), f"事件序号不连续: {ns}"
    finally:
        os.environ.pop("SSE_OUT_LEDGER", None)


def _ledger_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "assistant_sse_out" in r.getMessage()]


def test_diag_endpoint_gated_and_persists(monkeypatch, tmp_path):
    """SSE_DIAG_LEDGER 不设＝404；置 1＝批次落 sse_client_ledger.log 原样可读。"""
    bid = _mk_book()
    entries = [{"kind": "event", "detail": "run_start", "run": "r1", "bytes": 42, "t": 1}]
    # 闸不设：404 静默
    r = client.post(
        f"/api/novels/{bid}/assistant/diagnostics/sse-ledger",
        json={"entries": entries},
        headers={"Authorization": "Bearer tok-sseprobe"},
    )
    assert r.status_code == 404
    # 置闸：落盘可读
    from config import DATA_ROOT

    monkeypatch.setenv("SSE_DIAG_LEDGER", "1")
    r = client.post(
        f"/api/novels/{bid}/assistant/diagnostics/sse-ledger",
        json={"entries": entries},
        headers={"Authorization": "Bearer tok-sseprobe"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["accepted"] == 1
    log_path = os.path.join(DATA_ROOT, "logs", "sse_client_ledger.log")
    assert os.path.exists(log_path)
    line = json.loads(open(log_path, encoding="utf-8").read().splitlines()[-1])  # noqa: SIM115
    assert line["kind"] == "event"
    assert line["detail"] == "run_start"
    assert line["novel_id"] == bid
    assert "received_at" in line
    # 坏载荷：422 结构化拒绝
    r = client.post(
        f"/api/novels/{bid}/assistant/diagnostics/sse-ledger",
        json={"entries": []},
        headers={"Authorization": "Bearer tok-sseprobe"},
    )
    assert r.status_code == 422
