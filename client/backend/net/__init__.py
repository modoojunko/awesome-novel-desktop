"""出网分层包（c-happy-eyeballs-dialer 归并）：拨号/工厂/闸三关注点单地。

- `dialer`：RFC8305 竞速拨号后端与 transport（TCP 连接建立语义）
- `client`：build_async_client/build_sync_client 出网唯一工厂（默认竞速 transport
  ＋trust_env 降级策略）
- `guard`：出站安全闸（https＋可信域＋DNS 分类拒私网/fake-ip；策略集仍留在调用点）

旧路径 `http_client` / `outbound_guard` 为兼容 shim（re-export，零行为变更）；
新代码一律从 `net.` 导入。
"""
