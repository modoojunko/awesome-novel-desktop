# backend/http_client.py
"""出网 HTTP 客户端统一工厂（c-httpx-socks-fallback）。

后端全部出网 httpx 调用经此构造（AsyncClient×7＋同步 Client×2）；openai/anthropic
SDK 经 ai_client 注入 `http_client=build_async_client()` 共享本工厂（SDK 传输层
已迁 httpx2 者拒收注入，见 ai_client._sdk_with_race_fallback 的回落口径）。

为什么需要工厂：httpx trust_env=True 读系统代理与环境变量，SOCKS 形态代理在
构造期即 `import socksio`——打包产物缺该包时 AsyncClient/Client 构造直接抛
ImportError，调用期 except（Timeout/RequestError）接不住，业务端点 500
（2026-10-08 用户实机实锤：SOCKS 系统代理下 check-auth/update-check 连续 500、
登录检测永久失败）。工厂把构造期异常收敛为「降级 trust_env=False 直连重建」：
代理配置问题最坏退化为直连，绝不 500（spec outbound-http-client）。

两条实现硬约束（design D3，破坏即静默炸测试/漏参数）：
- 晚绑定：必须以 `httpx.AsyncClient(...)`/`httpx.Client(...)` 模块属性形态调用，
  不得 `from httpx import AsyncClient` 导入期绑定——既有测试夹具
  `monkeypatch.setattr(<模块>.httpx, "AsyncClient", fake)` 依赖属性拦截。
- kwargs 全量透传：timeout/follow_redirects/transport 等原样传给真 client。
"""

import logging
import urllib.parse
import urllib.request
from typing import Any

import httpx

logger = logging.getLogger("http_client")


def _redact(url: str) -> str:
    """单条代理 URL 脱敏：只留 scheme＋host:port，剔除 userinfo。

    代理 URL 可能内嵌凭据（socks5://user:pass@host:port），app.log 是回传用户的
    求诊文件——ai_client._host_of 判例：完整 URL 不进日志。
    """
    try:
        u = urllib.parse.urlsplit(url if "//" in url else f"//{url}", scheme="http")
        host = u.hostname or "?"
        if u.port:
            host = f"{host}:{u.port}"
        return f"{u.scheme}://{host}"
    except ValueError:
        return "<malformed>"


def _proxy_summary() -> str:
    """当前进程可见的代理配置摘要（降级留痕用；无凭据）。"""
    try:
        proxies = dict(urllib.request.getproxies())
    except Exception:  # noqa: BLE001 — 摘要失败不影响降级本身
        return "<getproxies failed>"
    if not proxies:
        return "none"
    return ",".join(f"{k}={_redact(str(v))}" for k, v in sorted(proxies.items()))


def _log_degrade(exc: Exception) -> None:
    logger.warning(
        "event=outbound_client_degrade exc=%s proxies=%s —— 降级直连（trust_env=False）",
        exc,
        _proxy_summary(),
    )


def _race_mounts(kwargs: dict, transport_cls) -> dict | None:
    """按 httpx 既有 env 代理语义构造竞速 mounts（c-happy-eyeballs-dialer）。

    显式 transport/proxy/mounts 由调用方全权（原样透传不注入）；否则复用
    httpx._utils.get_environment_proxies（与 Client(trust_env=True) 同一解析）
    把环境代理逐条挂上竞速 transport——显式 transport 会屏蔽 env 代理，
    所以注入必须连 mounts 一起接管，语义才与 httpx 原生等价。
    """
    if kwargs.get("transport") is not None or kwargs.get("proxy") is not None:
        return None
    if kwargs.get("mounts"):
        return None
    from httpx._utils import get_environment_proxies

    trust_env = kwargs.get("trust_env", True)
    env = get_environment_proxies() if trust_env else {}
    if not env:
        return None
    return {
        pattern: transport_cls(proxy=proxy, trust_env=trust_env)
        for pattern, proxy in env.items()
    }


def build_async_client(**kwargs: Any) -> httpx.AsyncClient:
    """出网 AsyncClient 统一入口；构造期异常降级 trust_env=False 直连重建。

    只接构造期异常（代理配置类：ImportError/畸形代理 ValueError 等）；构造成功后
    的使用期异常不接——那是各调用点既有错误路径（Timeout/RequestError → code=-1）。
    无环境代理：默认 transport＝RFC8305 竞速拨号（HappyAsyncTransport）；
    有环境代理：竞速 transport 逐条挂 mounts（与 httpx 原生 env 代理语义等价）；
    显式 transport/proxy/mounts 时不覆盖。
    """
    from net.dialer import HappyAsyncTransport

    kw = dict(kwargs)
    injected = False
    if kw.get("transport") is None and "proxy" not in kw:
        mounts = _race_mounts(kw, HappyAsyncTransport)
        if mounts:
            kw["mounts"] = {**(kw.get("mounts") or {}), **mounts}
            injected = True
        else:
            kw["transport"] = HappyAsyncTransport(trust_env=kw.get("trust_env", True))
            injected = True
    try:
        return httpx.AsyncClient(**kw)
    except Exception as exc:  # noqa: BLE001 — 降级是本工厂的存在理由，见模块 docstring
        _log_degrade(exc)
        kw = {**kw, "trust_env": False}
        if injected:  # 注入物随降级重建：直连池＋无代理 mounts（对齐 httpx 原语义）
            kw.pop("mounts", None)
            kw["transport"] = HappyAsyncTransport(trust_env=False)
        return httpx.AsyncClient(**kw)


def build_sync_client(**kwargs: Any) -> httpx.Client:
    """出网同步 Client 统一入口；降级语义与 build_async_client 相同。"""
    from net.dialer import HappySyncTransport

    kw = dict(kwargs)
    injected = False
    if kw.get("transport") is None and "proxy" not in kw:
        mounts = _race_mounts(kw, HappySyncTransport)
        if mounts:
            kw["mounts"] = {**(kw.get("mounts") or {}), **mounts}
            injected = True
        else:
            kw["transport"] = HappySyncTransport(trust_env=kw.get("trust_env", True))
            injected = True
    try:
        return httpx.Client(**kw)
    except Exception as exc:  # noqa: BLE001 — 同上
        _log_degrade(exc)
        kw = {**kw, "trust_env": False}
        if injected:  # 注入物随降级重建（同异步口径）
            kw.pop("mounts", None)
            kw["transport"] = HappySyncTransport(trust_env=False)
        return httpx.Client(**kw)
