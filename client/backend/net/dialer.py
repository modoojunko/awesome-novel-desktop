"""RFC8305 竞速拨号层（c-happy-eyeballs-dialer）。

httpcore 默认后端按 getaddrinfo 顺序单地址拨号，无回退——目标域名的坏 v6
（SYN 黑洞）会占满连接超时窗（真机实诊 2026-12-06：deepseek v6 死路 →
AI 步 20.5s 超时；无 AAAA 的 kimi/minimax 同窗正常）。本模块给 TCP 连接
建立补上 RFC8305 语义：首选地址立即拨，其余地址按交错间隔竞速，首个
握手完成者胜出、其余关闭。只管 TCP 连接；TLS/HTTP/SSE/超时语义不变。

- 安全闸（outbound_guard）在本层之外（URL 层只读分类），互不影响。
- 代理形态由 transport 复刻 httpx pool 构造（直连/http/https/socks 分支），
  竞速对代理主机地址同样生效。
- 兼容锚：httpx>=0.27（transport 复刻面）；httpcore 1.0.x（backend 接口）。
"""

from __future__ import annotations

import select
import socket
import ssl
import time
from collections.abc import Callable, Coroutine
from typing import Any

import anyio
import httpcore
import httpx
from httpcore._backends.anyio import AnyIOBackend, AnyIOStream
from httpcore._backends.base import NetworkBackend
from httpcore._backends.sync import SyncBackend, SyncStream
from httpcore._exceptions import ConnectError, ConnectTimeout
from httpcore._sync.connection_pool import ConnectionPool as SyncConnectionPool
from httpcore._sync.http_proxy import HTTPProxy as SyncHTTPProxy
from httpcore._sync.socks_proxy import SOCKSProxy as SyncSOCKSProxy
from httpx._models import URL

# RFC8305 建议的地址族交错间隔（秒）
STAGGER_SECONDS = 0.25

ExcMap = {TimeoutError: ConnectTimeout, OSError: ConnectError}


def _resolve_addrs(host: str, port: int) -> list[tuple]:
    """系统解析 → 去重保序的 sockaddr 列表（RFC6724 序，v6 优先随系统）。

    解析失败映射 httpcore ConnectError——默认后端经 anyio exc_map 同样映射
    （gaierror⊂OSError），race 路在源头保持异常族一致（review P1）。
    """
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise ConnectError(f"resolve {host!r}: {exc}") from exc
    addrs: list[tuple] = []
    for info in infos:
        sa = info[-1]
        if sa not in addrs:
            addrs.append(sa)
    return addrs


class HappyAsyncBackend(httpcore.AsyncNetworkBackend):
    """异步竞速拨号后端：多地址交错竞速，单地址/其余委派默认后端。"""

    def __init__(
        self,
        stagger: float = STAGGER_SECONDS,
        _base: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._stagger = stagger
        self._base = _base or AnyIOBackend()  # 真默认后端（抽象基类 connect_tcp 是 NotImplementedError）
        # 测试 seam：单地址拨号协程（host, port, timeout, local_address）→ stream
        self._connect_addr: Callable[
            [str, int, float | None, str | None], Coroutine[Any, Any, AnyIOStream]
        ] = self._connect_addr_default

    async def _connect_addr_default(
        self, host: str, port: int, timeout: float | None, local_address: str | None
    ) -> AnyIOStream:
        with anyio.fail_after(timeout):
            stream = await anyio.connect_tcp(
                remote_host=host, remote_port=port, local_host=local_address
            )
        return AnyIOStream(stream)

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        addrs = _resolve_addrs(host, port)
        if len(addrs) <= 1:
            return await self._base.connect_tcp(
                host, port, timeout=timeout, local_address=local_address,
                socket_options=socket_options,
            )
        deadline = None if timeout is None else anyio.current_time() + timeout
        winner: list[httpcore.AsyncNetworkStream] = []
        errors: list[Exception] = []

        async def _attempt(sa: tuple, delay: float) -> None:
            if delay:
                await anyio.sleep(delay)
            if deadline is not None and anyio.current_time() >= deadline:
                errors.append(ConnectTimeout(f"race deadline {sa}"))
                return
            remaining = None if deadline is None else deadline - anyio.current_time()
            host_ip = sa[0] if isinstance(sa[0], str) else sa[0].decode()
            try:
                stream = await self._connect_addr(host_ip, port, remaining, local_address)
            except Exception as exc:  # noqa: BLE001 — 竞速收集败者
                # 归一到 httpcore 异常族：SDK/httpx 才会识别成可重试的连接超时；
                # anyio.fail_after 抛的是内建 TimeoutError（SDK 不认识，直接判死）。
                mapped = ExcMap.get(type(exc))
                if mapped is not None and not isinstance(exc, mapped):
                    exc = mapped(str(exc) or type(exc).__name__)
                errors.append(exc)
                return
            if not winner:
                winner.append(stream)
            else:  # 胜者已定后完成的败者：显式关流（20ms 轮询窗内双连完成即泄漏）
                await stream.aclose()

        # 首选立即，其余按 stagger 交错；首胜即收口（cancel 败者任务）。
        # socket_options：anyio 流默认已开 TCP_NODELAY，自定义选项竞速路不逐一套用。
        async with anyio.create_task_group() as tg:

            async def _wait_winner() -> None:
                while not winner and len(errors) < len(addrs):
                    await anyio.sleep(0.02)
                if winner:
                    tg.cancel_scope.cancel()

            tg.start_soon(_wait_winner)
            for i, sa in enumerate(addrs):
                tg.start_soon(_attempt, sa, self._stagger * i)
        if winner:
            return winner[0]
        raise errors[-1] if errors else ConnectError("all race attempts failed")


class HappySyncBackend(NetworkBackend):
    """同步竞速拨号后端：非阻塞 select 循环交错竞速。"""

    def __init__(
        self,
        stagger: float = STAGGER_SECONDS,
        _base: NetworkBackend | None = None,
    ) -> None:
        self._stagger = stagger
        self._base = _base or SyncBackend()  # 真默认后端（抽象基类 connect_tcp 是 NotImplementedError）

    def connect_tcp(  # noqa: PLR0912 — 状态机分支直排
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.SyncNetworkStream:
        addrs = _resolve_addrs(host, port)
        if len(addrs) <= 1:
            return self._base.connect_tcp(
                host, port, timeout=timeout, local_address=local_address,
                socket_options=socket_options,
            )
        deadline = None if timeout is None else time.monotonic() + timeout
        pending: list[tuple[tuple, socket.socket, float]] = []  # (sa, sock, start_at)
        started: list[tuple[socket.socket, tuple]] = []
        winner: socket.socket | None = None
        last_exc: Exception | None = None

        def _spawn(sa: tuple, start_at: float) -> None:
            family = sa[1] if len(sa) == 4 else socket.AF_INET
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.setblocking(False)
            pending.append((sa, sock, start_at))

        for i, sa in enumerate(addrs):
            _spawn(sa, time.monotonic() + self._stagger * i)

        while pending or started:
            now = time.monotonic()
            while pending and pending[0][2] <= now:
                sa, sock, _ = pending.pop(0)
                try:
                    sock.connect(sa)
                    winner = sock  # 立即成功（罕见，本地/回环）
                except BlockingIOError:
                    started.append((sock, sa))
                except OSError as exc:
                    sock.close()
                    last_exc = exc
                if winner:
                    break
            if winner:
                break
            if deadline is not None and now >= deadline and not pending:
                break
            r: list[socket.socket] = []
            if started:
                _, writable, _ = select.select([], [s for s, _ in started], [], 0.05)
                r = writable
            for sock in r:
                err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if err == 0:
                    winner = sock
                    break
                last_exc = OSError(err, f"connect errno={err}")
            if winner:
                break
            if deadline is not None and time.monotonic() >= deadline:
                break

        for sock, _sa in started:
            if sock is not winner:
                sock.close()
        for _sa, sock, _t in pending:
            sock.close()
        if winner:
            winner.setblocking(True)
            return SyncStream(winner)
        if last_exc is not None:
            raise ConnectError(str(last_exc))
        raise ConnectTimeout("race deadline exceeded")


# ── httpx transport：复刻 0.27/0.28 pool 构造三分支 ＋ 注入竞速后端 ────────────
# httpx 的 AsyncHTTPTransport/HTTPTransport 不透传 network_backend，这里以子类
# 重写 __init__ 复刻其 pool 构造（默认直连/http-https 代理/socks 代理），唯一
# 差异是每条 pool 都挂竞速后端。请求/响应胶水（handle_request 等）沿用父类。

from httpx._config import (  # noqa: E402
    DEFAULT_LIMITS,
    Limits,
    Proxy,
    create_ssl_context,
)
from httpx._types import CertTypes, ProxyTypes  # noqa: E402


class HappyAsyncTransport(httpx.AsyncHTTPTransport):
    def __init__(
        self,
        verify: ssl.SSLContext | str | bool = True,
        cert: CertTypes | None = None,
        trust_env: bool = True,
        http1: bool = True,
        http2: bool = False,
        limits: Limits = DEFAULT_LIMITS,
        proxy: ProxyTypes | None = None,
        uds: str | None = None,
        local_address: str | None = None,
        retries: int = 0,
        socket_options: Any = None,
        stagger: float = STAGGER_SECONDS,
    ) -> None:
        proxy = Proxy(url=proxy) if isinstance(proxy, (str, URL)) else proxy
        ssl_context = create_ssl_context(verify=verify, cert=cert, trust_env=trust_env)
        backend = HappyAsyncBackend(stagger=stagger)
        common = {
            "ssl_context": ssl_context,
            "max_connections": limits.max_connections,
            "max_keepalive_connections": limits.max_keepalive_connections,
            "keepalive_expiry": limits.keepalive_expiry,
            "http1": http1,
            "http2": http2,
            "socket_options": socket_options,
            "network_backend": backend,
        }
        if proxy is None:
            self._pool = httpcore.AsyncConnectionPool(
                uds=uds, local_address=local_address, retries=retries, **common
            )
        elif proxy.url.scheme in ("http", "https"):
            self._pool = httpcore.AsyncHTTPProxy(
                proxy_url=httpcore.URL(
                    scheme=proxy.url.raw_scheme,
                    host=proxy.url.raw_host,
                    port=proxy.url.port,
                    target=proxy.url.raw_path,
                ),
                proxy_auth=proxy.raw_auth,
                proxy_headers=proxy.headers.raw,
                proxy_ssl_context=proxy.ssl_context,
                **common,
            )
        elif proxy.url.scheme in ("socks5", "socks5h"):
            try:
                import socksio  # noqa: F401
            except ImportError as exc:  # pragma: no cover
                raise ImportError(
                    "Using SOCKS proxy, but the 'socksio' package is not installed. "
                    "Make sure to install httpx using `pip install httpx[socks]`."
                ) from exc
            common.pop("socket_options")  # 对齐 httpx：SOCKS 分支不收 socket_options
            self._pool = httpcore.AsyncSOCKSProxy(
                proxy_url=httpcore.URL(
                    scheme=proxy.url.raw_scheme,
                    host=proxy.url.raw_host,
                    port=proxy.url.port,
                    target=proxy.url.raw_path,
                ),
                proxy_auth=proxy.raw_auth,
                **common,
            )
        else:  # pragma: no cover
            raise ValueError(
                "Proxy protocol must be either 'http', 'https', 'socks5', or 'socks5h',"
                f" but got {proxy.url.scheme!r}."
            )


class HappySyncTransport(httpx.HTTPTransport):
    def __init__(
        self,
        verify: ssl.SSLContext | str | bool = True,
        cert: CertTypes | None = None,
        trust_env: bool = True,
        http1: bool = True,
        http2: bool = False,
        limits: Limits = DEFAULT_LIMITS,
        proxy: ProxyTypes | None = None,
        uds: str | None = None,
        local_address: str | None = None,
        retries: int = 0,
        socket_options: Any = None,
        stagger: float = STAGGER_SECONDS,
    ) -> None:
        proxy = Proxy(url=proxy) if isinstance(proxy, (str, URL)) else proxy
        ssl_context = create_ssl_context(verify=verify, cert=cert, trust_env=trust_env)
        backend = HappySyncBackend(stagger=stagger)
        common = {
            "ssl_context": ssl_context,
            "max_connections": limits.max_connections,
            "max_keepalive_connections": limits.max_keepalive_connections,
            "keepalive_expiry": limits.keepalive_expiry,
            "http1": http1,
            "http2": http2,
            "socket_options": socket_options,
            "network_backend": backend,
        }
        if proxy is None:
            self._pool = SyncConnectionPool(
                uds=uds, local_address=local_address, retries=retries, **common
            )
        elif proxy.url.scheme in ("http", "https"):
            self._pool = SyncHTTPProxy(
                proxy_url=httpcore.URL(
                    scheme=proxy.url.raw_scheme,
                    host=proxy.url.raw_host,
                    port=proxy.url.port,
                    target=proxy.url.raw_path,
                ),
                proxy_auth=proxy.raw_auth,
                proxy_headers=proxy.headers.raw,
                proxy_ssl_context=proxy.ssl_context,
                **common,
            )
        elif proxy.url.scheme in ("socks5", "socks5h"):
            try:
                import socksio  # noqa: F401
            except ImportError as exc:  # pragma: no cover
                raise ImportError(
                    "Using SOCKS proxy, but the 'socksio' package is not installed. "
                    "Make sure to install httpx using `pip install httpx[socks]`."
                ) from exc
            common.pop("socket_options")  # 对齐 httpx：SOCKS 分支不收 socket_options
            self._pool = SyncSOCKSProxy(
                proxy_url=httpcore.URL(
                    scheme=proxy.url.raw_scheme,
                    host=proxy.url.raw_host,
                    port=proxy.url.port,
                    target=proxy.url.raw_path,
                ),
                proxy_auth=proxy.raw_auth,
                **common,
            )
        else:  # pragma: no cover
            raise ValueError(
                "Proxy protocol must be either 'http', 'https', 'socks5', or 'socks5h',"
                f" but got {proxy.url.scheme!r}."
            )
