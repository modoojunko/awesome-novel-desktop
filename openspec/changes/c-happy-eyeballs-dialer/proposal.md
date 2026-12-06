## Why

2026-12-06 真机实诊：DeepSeek EdgeOne 的 IPv6 路径黑洞（v4 99ms 通、v6 SYN 静默丢），AI 助手步 20.5s 超时。根因是拨号层（httpcore 默认）按 getaddrinfo 顺序单地址拨号、无 RFC8305 回退——撞死 v6 打满超时窗。同窗无 AAAA 的域名（kimi/minimax）全程正常。用户拍板：拨号语义交还成熟实现（RFC8305 竞速回退），安全闸与 API 层不动。

## What Changes

- 出网归并为 `net/` 分层包（拨号/工厂/闸单地，旧路径 `http_client`/`outbound_guard` 转 re-export shim 零行为变更）：`net/dialer.py` 新增，RFC8305 竞速拨号后端（httpcore Async/Sync NetworkBackend）——解析出多地址时首选族立即拨、后续地址 250ms 交错竞速，首个 TCP 成功者胜出、败者关闭；单地址/解析失败语义不变。
- `net/client.py`＝原 `http_client.py` 迁入并挂 race transport（复刻 httpx 0.28 的 Async/SyncHTTPTransport pool 构造含代理分支，注入竞速后端）；`build_async_client`/`build_sync_client` 在调用方未显式传 transport 时默认启用。
- AI 栈注入：`ai_client` 构造 `AsyncOpenAI`/`AsyncAnthropic` 时传 `http_client=build_async_client()`，SDK 出网同享竞速拨号。
- 不动：`outbound_guard`（安全闸，URL 层只读分类）、SSE 流式/超时/取消语义、`trust_env` 降级策略、代理形态支持（竞速对代理主机同样生效）。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `outbound-http-client`: 新增「RFC8305 竞速拨号」requirement——多地址目标（如坏 v6＋好 v4）在连接超时窗内经回退自动成功；单地址与全败行为保持既有超时/异常语义；代理/UDS/本地地址等既有参数不回退。

## Impact

- `client/backend/net/`（dialer/client/guard 三件＋`__init__`）、根路径 `http_client.py`/`outbound_guard.py` 转 shim、`client/backend/ai_client.py`（SDK http_client 注入）。
- 全部出网消费方受益：AI/更新检查/提示词包/知识基线/朱雀/鉴权/图像/连接探测。
- 打包依赖零新增（仅用 httpcore 既有接口）；httpx==0.28.1 为兼容锚（transport 复刻面，测试钉行为）。
