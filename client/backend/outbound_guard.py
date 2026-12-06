"""兼容 shim（c-happy-eyeballs-dialer 归并）：实现已迁 `net.guard`；新代码从 net 导入。"""

from net.guard import classify_infos, validate_outbound

__all__ = ["classify_infos", "validate_outbound"]
