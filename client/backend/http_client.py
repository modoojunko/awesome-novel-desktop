"""兼容 shim（c-happy-eyeballs-dialer 归并）：实现已迁 `net.client`；新代码从 net 导入。"""

from net.client import build_async_client, build_sync_client

__all__ = ["build_async_client", "build_sync_client"]
