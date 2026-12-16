"""c-wkwebview-sse-sink-probe：客户端事件账本反向导出通道钉。

v1 SSE 服务侧账本已随旧对话路由退役；保留 diagnostic 端点闸控
（SSE_DIAG_LEDGER 置 1 才收；不设＝404 静默）与落盘完整性。
"""

import asyncio  # noqa: E402
import json  # noqa: E402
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
