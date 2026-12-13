## Context

真机实诊（2026-12-06）：deepseek v6 路径黑洞→AI 步 20.5s 超时；无 AAAA 的 kimi/minimax 同窗正常。httpcore 1.0.9 默认后端按 getaddrinfo 序单地址拨号（anyio.connect_tcp），无回退。httpx 0.28.1 的 AsyncHTTPTransport 不透传 network_backend（源码 pool 构造无此参）。AI 栈经 AsyncOpenAI/AsyncAnthropic（接受 http_client 参数）。

## Goals / Non-Goals

**Goals:** TCP 连接建立具备 RFC8305 竞速回退；覆盖异步＋同步＋AI SDK 三路；代理主机同样受益；零新依赖。
**Non-Goals:** 不动安全闸（outbound_guard）、不改 TLS/SSE/超时/重试语义、不做 v6 负缓存、不做全局 DNS 层改造。

## Decisions

1. **挂 httpcore 后端而非补丁 httpx**：自定义 `httpcore.AsyncNetworkBackend.connect_tcp` 做 RFC8305 race（返回胜出 `AnyIOStream`）；Sync 侧同构 `SyncNetworkBackend`。TLS/流由 httpcore 既有 start_tls/流接口接管，race 只管 TCP。
2. **transport 复刻 httpx 0.28 pool 构造**（直连＋http/https 代理＋socks 代理三分支各传 `network_backend=RaceBackend()`）：httpx 不透传该参，子类重写 `__init__` 复刻构造；httpx==0.28.1 为兼容锚，测试钉行为防漂移。
3. **注入两点**：`build_async_client/build_sync_client` 未显式传 transport 时默认 race transport（显式传参者尊重原值）；`ai_client._client_from_config` 给 SDK 传 `http_client=build_async_client()`。
4. **竞速参数**：交错间隔 250ms（RFC8305 建议）；无额外整轮重试——全败抛既有异常族。
5. **测试 seam**：race 后端的裸 TCP 连接经可注入的 `_open_socket` 协程，单测以假地址/假拨号钉四态（坏 v6 好约 v4 / 双族健康首选胜 / 全败 / 单地址），不碰真网。

## Risks / Trade-offs

- httpx 升级漂移：transport 复刻面随版本变——由钉子测试与 requirements 锚定。
- 连接建立每请求多一次解析＋可能多路并发 SYN：新连接才发生（httpcore 连接池复用），长流场景开销可忽略。
- SDK http_client 生命周期：AIClient 持有，随 SDK close 一并释放（现状 SDK 自建客户端同生命周期）。
