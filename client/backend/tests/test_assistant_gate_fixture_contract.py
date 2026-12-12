"""c-agent-card-protocol-unify：授权卡落库唯一规范形状契约钉。

真机实锤（2026-12-12）：停车前双写审计行（pending_gate）＋_consume 落库行
（authorization_card）两形状并存，前端回放只认第三种从未存在的形状 → 停车授权卡
回放必丢。本钉锁三件事：
1. 停车落库行数=1（gate_fn 停车前不再写审计行）；
2. 落库行形状与 fixture（真机样本脱敏）的 canonical 行全等（role/card_kind/payload 键集）；
3. fixture 是前后端共享契约（前端 mapper round-trip 测试读同一文件）——改形状必先改 fixture，
   双侧变红。
"""

import asyncio  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
from datetime import UTC, datetime  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

_tmp_root = tempfile.mkdtemp(prefix="ai-novel-gate-fixture-")
_tmp_db = tempfile.NamedTemporaryFile(suffix="_gate_fixture.db", delete=False)  # noqa: SIM115
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmp_db.name}"
os.environ["DATA_ROOT"] = _tmp_root

from db import Base, engine  # noqa: E402

_CFG = os.path.join(_tmp_root, "config.json")

from fastapi.testclient import TestClient  # noqa: E402

import auth_local.middleware as _mw  # noqa: E402
import auth_local.service as _service  # noqa: E402
from main import app  # noqa: E402


async def _setup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


asyncio.run(_setup())

client = TestClient(app)

FIXTURE = Path(__file__).parent / "fixtures" / "assistant_gate_session.jsonl"


@pytest.fixture(scope="session", autouse=True)
def _startup():
    with client:
        yield


def _set_session():
    _mw.CONFIG_FILE = _CFG
    _service.CONFIG_FILE = _CFG
    cfg = _service.get_local_config()
    cfg.update({
        "tier": "max",
        "token": "tok-gatefixture",
        "username": "gatefixture",
        "last_login_at": datetime.now(UTC).isoformat(),
    })
    _service.save_local_config(cfg)


@pytest.fixture(autouse=True)
def _fresh_config():
    _orig = _mw.CONFIG_FILE
    _set_session()
    # 自愈前任残留（组合跑互染实锤）：test_api_key_config.TestSaveGate 把
    # app.dependency_overrides[get_current_user] 覆盖后不清理——全局残留让
    # 本测试的 chat 变成 override 的 user_id，会话 meta 归属错乱、读回 0 行
    # （基线 stop_requires_auth 组合红同源，挂账存量不在此修）。
    from auth_local.middleware import get_current_user as _gcu
    from main import app as _app
    _app.dependency_overrides.pop(_gcu, None)
    yield
    if os.path.exists(_CFG):
        os.remove(_CFG)
    _mw.CONFIG_FILE = _orig


def _mk_book() -> str:
    r = client.post(
        "/api/novels",
        json={"name": f"gate-fixture-{datetime.now(UTC).timestamp()}", "source": "manual"},
        headers={"Authorization": "Bearer tok-gatefixture"},
    )
    assert r.status_code in (200, 201), r.text
    return r.json()["id"]


def _canonical_fixture_row() -> dict:
    """fixture 中 canonical 授权卡行（event+card_kind=gate+authorization_card）。"""
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        m = json.loads(line)
        if m.get("role") == "event" and m.get("card_kind") == "gate":
            return m
    raise AssertionError("fixture 缺 canonical gate 行")


def _legacy_pending_row() -> dict:
    """fixture 中 legacy 审计行（event+pending_gate，无 card_kind）。"""
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        m = json.loads(line)
        if m.get("role") == "event" and (m.get("payload") or {}).get("pending_gate"):
            return m
    raise AssertionError("fixture 缺 legacy pending_gate 行")


def test_fixture_shapes_present():
    """fixture 自身形状自检：canonical 行与 legacy 行共存（历史与现状双锚）。"""
    c = _canonical_fixture_row()
    assert c["payload"]["authorization_card"]["gateId"]
    assert "pending_gate" not in c["payload"]
    p = _legacy_pending_row()
    assert p["payload"]["pending_gate"]["gate_id"]
    assert not p.get("card_kind")


@pytest.mark.asyncio
async def test_gate_parking_persists_single_canonical_row(monkeypatch):
    """停车一次，落库恰一行且形状＝fixture canonical 行。"""
    bid = _mk_book()
    import ai_client
    import ai_state
    import assistant.router as router_mod

    async def _fake_get_client(project_id):
        class _F:
            def resolve(self, alias):
                return "fake-model"

            def supports_native_tools(self):
                return False

        return _F()

    async def _fake_has_key(db, user_id):
        return True

    async def _fake_run(self, user_input, prime=None):
        yield {"type": "run_start", "runId": "canon1"}
        async for ev in self.gate_fn(
            "write_settings_field",
            {"stype": "story", "field": "synopsis", "value": "契约钉前提"},
        ):
            yield ev

    monkeypatch.setattr(ai_client, "get_ai_client_for_novel", _fake_get_client)
    monkeypatch.setattr(ai_state, "user_has_ai_key", _fake_has_key)
    monkeypatch.setattr(router_mod.AgentLoop, "run", _fake_run)

    parked = threading.Event()
    gate_id: dict[str, str] = {}
    types: list[str] = []

    def _consume():
        with client.stream(
            "POST",
            f"/api/novels/{bid}/assistant/chat",
            json={"message": "把前提写进去", "page": "set:genre", "thread": "set:genre"},
            headers={"Authorization": "Bearer tok-gatefixture"},
        ) as resp:
            assert resp.status_code == 200, resp.status_code
            for line in resp.iter_lines():
                if not line.startswith("data: "):
                    continue
                try:
                    ev = json.loads(line[len("data: "):])
                except ValueError:
                    continue
                types.append(str(ev.get("type")))
                if ev.get("type") == "permission_required":
                    gate_id["id"] = str(ev.get("gateId") or "")
                    parked.set()
                    # 不断开：断开会取消 run，落库可能未完成。批复 denied 让
                    # 循环自然收口（_consume 落库在事件处理内，收口前必完成）。
                    r = client.post(
                        f"/api/novels/{bid}/assistant/approve",
                        json={"gateId": gate_id["id"], "decision": "denied"},
                        headers={"Authorization": "Bearer tok-gatefixture"},
                    )
                    assert r.status_code == 200, r.text

    reader = threading.Thread(target=_consume, daemon=True)
    reader.start()
    try:
        assert parked.wait(10), "授权卡没有在停车前到达"
        reader.join(30)
    finally:
        client.post(
            f"/api/novels/{bid}/assistant/stop",
            json={"thread": "set:genre"},
            headers={"Authorization": "Bearer tok-gatefixture"},
        )
        reader.join(10)
    # _fake_run 迭代器穷尽即收口（run_end 由真 loop 产出，替换后不出现）——
    # 收口走 _finalize，落库与其异步完成，读档前稍候
    import time as _time
    deadline = _time.time() + 5

    # 读落库 jsonl：停车一次＝恰一行授权记录，形状＝canonical
    from assistant import session_store as ss

    session = await ss.get_or_create_session(
        user_id="gatefixture", novel_id=bid, thread_key="set:genre"
    )
    rows = []
    while _time.time() < deadline:
        rows = await ss.load_messages(session)
        if any(json.loads(m.payload_json or "{}").get("authorization_card") for m in rows):
            break
        await asyncio.sleep(0.05)
    rows = await ss.load_messages(session)
    def _payload(m):
        return json.loads(m.payload_json or "{}")

    gate_rows = [m for m in rows
                 if _payload(m).get("authorization_card")
                 or _payload(m).get("pending_gate")]
    # 诊断现场（组合互染定位用）：书目录全部会话文件的行数与形状
    def _dump_novel_dir() -> str:
        import glob as _glob
        out = []
        for p in sorted(_glob.glob(
            os.path.join(getattr(ss, "DATA_ROOT", ""), "sessions", bid, "*.jsonl")
        )):
            try:
                with open(p, encoding="utf-8") as f:
                    n = sum(1 for _ in f)
                out.append(f"{os.path.basename(p)}:{n}行")
            except OSError:
                out.append(f"{os.path.basename(p)}:读失败")
        return "书目录=" + (",".join(out) or "空") + f" 读取会话={session.path}"
    assert len(gate_rows) == 1, (
        f"停车应恰落一行授权记录，实得 {len(gate_rows)} 行："
        + json.dumps([sorted(_payload(m).keys()) for m in gate_rows], ensure_ascii=False)
        + "；" + _dump_novel_dir()
    )
    row = gate_rows[0]
    canon = _canonical_fixture_row()
    assert row.role == canon["role"] == "event"
    assert row.card_kind == canon["card_kind"] == "gate"
    auth = _payload(row)["authorization_card"]
    canon_auth = canon["payload"]["authorization_card"]
    assert sorted(auth.keys()) == sorted(canon_auth.keys()), (
        "payload.authorization_card 键集与 fixture 漂移："
        f"落库={sorted(auth.keys())} fixture={sorted(canon_auth.keys())}"
    )
    assert auth["gateId"] == gate_id["id"]
    assert row.status != "streaming", "规范形状行不得以 streaming 悬挂（旧审计行的病灶）"
    # 停车前审计行已退役：pending_gate 不再出现
    assert not any(_payload(m).get("pending_gate") for m in rows)
