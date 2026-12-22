"""RFC8305 竞速拨号四态钉＋注入断言（c-happy-eyeballs-dialer）。

不碰真网：异步侧 monkeypatch `_connect_addr`/`_resolve_addrs`；
同步侧用真回环（活监听＋死端口）钉「非首选地址健康也胜出」。
"""
import asyncio
import socket
import threading
import time

import pytest
from httpcore._exceptions import ConnectError, ConnectTimeout

from net import dialer
from net.dialer import HappyAsyncBackend, HappySyncBackend

DEAD_V6 = "2001:db8::bad"
OK_V4 = "192.0.2.10"


def _ok_stream():
    return object()


@pytest.mark.asyncio
async def test_v6_dead_v4_alive_wins_fast(monkeypatch):
    """坏 v6（挂满窗）＋好 v4：竞速窗内 v4 胜，总耗时不打满超时窗。"""
    monkeypatch.setattr(dialer, "_resolve_addrs", lambda h, p: [(DEAD_V6, p, 0, 0), (OK_V4, p, 0, 0)])
    b = HappyAsyncBackend(stagger=0.05)

    async def fake_connect(addr, port, timeout, local_address):
        if addr == DEAD_V6:
            await asyncio.sleep(5)
            raise ConnectError("hang")
        return _ok_stream()

    monkeypatch.setattr(b, "_connect_addr", fake_connect)
    t0 = time.monotonic()
    stream = await b.connect_tcp("example.com", 443, timeout=5)
    assert stream is not None
    assert time.monotonic() - t0 < 1.5


@pytest.mark.asyncio
async def test_both_alive_preferred_wins(monkeypatch):
    """双族健康：解析序首选（v6）胜出，不无谓绕开。"""
    monkeypatch.setattr(dialer, "_resolve_addrs", lambda h, p: [(DEAD_V6, p, 0, 0), (OK_V4, p, 0, 0)])
    b = HappyAsyncBackend(stagger=0.05)
    seen = []

    async def fake_connect(addr, port, timeout, local_address):
        seen.append(addr)
        return _ok_stream()

    monkeypatch.setattr(b, "_connect_addr", fake_connect)
    await b.connect_tcp("example.com", 443, timeout=5)
    assert seen[0] == DEAD_V6


@pytest.mark.asyncio
async def test_all_fail_raises(monkeypatch):
    """全败：抛连接异常族（不静默换路重试整轮）。"""
    monkeypatch.setattr(dialer, "_resolve_addrs", lambda h, p: [(DEAD_V6, p, 0, 0), (OK_V4, p, 0, 0)])
    b = HappyAsyncBackend(stagger=0.05)

    async def fake_connect(addr, port, timeout, local_address):
        raise ConnectError(f"down {addr}")

    monkeypatch.setattr(b, "_connect_addr", fake_connect)
    with pytest.raises(ConnectError):
        await b.connect_tcp("example.com", 443, timeout=2)


@pytest.mark.asyncio
async def test_single_addr_delegates(monkeypatch):
    """单地址（无 AAAA 形态）：直拨委派默认后端，无竞速开销。"""
    monkeypatch.setattr(dialer, "_resolve_addrs", lambda h, p: [(OK_V4, p, 0, 0)])
    b = HappyAsyncBackend(stagger=0.05)
    sentinel = _ok_stream()

    async def fake_base(host, port, **kw):
        return sentinel

    monkeypatch.setattr(b._base, "connect_tcp", fake_base)
    assert await b.connect_tcp("example.com", 443, timeout=5) is sentinel


def _listener():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    t = threading.Thread(target=srv.accept, daemon=True)
    t.start()
    return srv


def test_sync_dead_port_alive_port_wins():
    """同步竞速：首选死端口（refused）→ 后继活端口胜出（真回环）。"""
    srv = _listener()
    try:
        live_port = srv.getsockname()[1]
        dead = socket.socket()
        dead.bind(("127.0.0.1", 0))
        dead_port = dead.getsockname()[1]
        dead.close()
        b = HappySyncBackend(stagger=0.02)
        addrs = [("127.0.0.1", dead_port), ("127.0.0.1", live_port)]
        monkey_addr = pytest.MonkeyPatch()
        monkey_addr.setattr(dialer, "_resolve_addrs", lambda h, p: addrs)
        try:
            stream = b.connect_tcp("example.com", 443, timeout=5)
            assert stream is not None
        finally:
            monkey_addr.undo()
    finally:
        srv.close()


def test_build_clients_default_race_transport(monkeypatch):
    """build_* 默认挂竞速 transport；显式传 transport 被尊重。"""
    from http_client import build_async_client, build_sync_client
    from net.dialer import HappyAsyncTransport, HappySyncTransport

    c = build_async_client()
    assert isinstance(c._transport, HappyAsyncTransport)
    s = build_sync_client()
    assert isinstance(s._transport, HappySyncTransport)
    custom = HappyAsyncTransport()
    assert build_async_client(transport=custom)._transport is custom


def test_ai_client_injects_race_http_client(monkeypatch):
    """AI SDK 构造注入竞速 http_client（fake SDK 抓 kwargs）。"""
    import ai_client

    captured = {}

    class FakeSDK:
        def __init__(self, **kw):
            captured.update(kw)
            self.chat = type("C", (), {"completions": None})()
            self.messages = type("M", (), {"create": None})()

    monkeypatch.setattr(ai_client, "AsyncOpenAI", FakeSDK)
    client = ai_client.AIClient(
        api_key="sk-x", base_url="https://api.xx.com/v1", model="m", vendor="deepseek",
    )
    client._init_client(
        api_key="sk-x", base_url="https://api.xx.com/v1", api_format="openai",
        timeout=None, max_retries=0,
    )
    assert captured.get("http_client") is not None


def test_ai_client_sdk_rejection_falls_back(monkeypatch):
    """stub/真 SDK（httpx2 口径）拒收注入 → 剥 http_client 回落自建，不炸构造。"""
    import ai_client

    built = {}

    class RejectingSDK:
        def __init__(self, **kw):
            if "http_client" in kw:
                raise TypeError(
                    "Invalid `http_client` argument; `httpx.AsyncClient` is from the "
                    "`httpx` package, but this SDK uses `httpx2`."
                )
            built.update(kw)
            self.chat = type("C", (), {"completions": None})()
            self.messages = type("M", (), {"create": None})()

    monkeypatch.setattr(ai_client, "AsyncOpenAI", RejectingSDK)
    client = ai_client.AIClient(
        api_key="sk-x", base_url="https://api.xx.com/v1", model="m", vendor="deepseek",
    )
    client._init_client(
        api_key="sk-x", base_url="https://api.xx.com/v1", api_format="openai",
        timeout=None, max_retries=0,
    )
    assert "http_client" not in built  # 回落自建
    assert isinstance(client._client, RejectingSDK)


@pytest.mark.asyncio
async def test_resolve_failure_maps_to_connect_error(monkeypatch):
    """review P1：解析失败（gaierror）SHALL 映射 httpcore ConnectError，不裸穿。"""
    import socket as _socket

    def boom(host, port, **kw):
        raise _socket.gaierror(8, "nodename nor servname")

    monkeypatch.setattr(dialer.socket, "getaddrinfo", boom)
    b = HappyAsyncBackend(stagger=0.05)
    with pytest.raises(ConnectError):
        await b.connect_tcp("no-such-host.invalid", 443, timeout=4)
    sb = HappySyncBackend(stagger=0.05)
    with pytest.raises(ConnectError):
        sb.connect_tcp("no-such-host.invalid", 443, timeout=4)


@pytest.mark.asyncio
async def test_race_timeout_maps_to_connect_timeout_for_sdk_retry(monkeypatch):
    """竞速拨号 AnyIO 的 builtin TimeoutError 须归一 httpcore.ConnectTimeout，
    否则 SDK 不识别为超时、不重试，直接以裸 TimeoutError 判死模型调用。"""
    monkeypatch.setattr(
        dialer, "_resolve_addrs", lambda h, p: [(DEAD_V6, p, 0, 0), (OK_V4, p, 0, 0)]
    )
    b = HappyAsyncBackend(stagger=0.05)

    async def fake_connect(addr, port, timeout, local_address):
        raise TimeoutError("connect window elapsed")

    monkeypatch.setattr(b, "_connect_addr", fake_connect)
    with pytest.raises(ConnectTimeout) as ei:
        await b.connect_tcp("example.com", 443, timeout=2)
    assert "connect window elapsed" in str(ei.value)
