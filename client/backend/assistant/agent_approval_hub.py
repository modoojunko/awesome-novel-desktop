"""进程内审批决定唤醒（c-agent-policy-approval 2.4 接线）。

executor 的 gate async-generator 在同一个进程内停车等待批准；作者
approve/deny/cancel/expire 写入 SQLite 并**事务提交后**，经这里唤醒等待中的
gate，让它重新读取审批行/run 状态并按终态继续。不是跨进程消息总线，也不
持久化任何决定（决定本身在 ``agent_approvals``）。

正确性依赖调用方只在成功提交后通知；等待方在注册 waiter 后仍会重新读一次
数据库，并在超时/轮询时复核，因此：

- 决定在 waiter 注册前到达 → 注册后的读库会看到终态；
- 决定在注册后、await 前到达 → 通知 event 已置位（先 clear 再读库）；
- 跨进程或漏通知 → 有界轮询会读库兜底。
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable


class ApprovalDecisionHub:
    """approval_id → 等待者 asyncio.Event 的进程内广播（单事件循环使用）。"""

    def __init__(self) -> None:
        self._waiters: dict[str, list[asyncio.Event]] = {}

    def register(self, approval_id: str) -> asyncio.Event:
        """注册一个等待者并返回其 Event（调用方必须在 finally unregister）。"""
        event = asyncio.Event()
        self._waiters.setdefault(str(approval_id), []).append(event)
        return event

    def unregister(self, approval_id: str, event: asyncio.Event) -> None:
        key = str(approval_id)
        waiters = self._waiters.get(key)
        if not waiters:
            return
        try:
            waiters.remove(event)
        except ValueError:
            return
        if not waiters:
            self._waiters.pop(key, None)

    def notify(self, approval_id: str) -> int:
        """置位该审批的全部等待者（返回唤醒数；无等待者时幂等 no-op）。"""
        waiters = self._waiters.get(str(approval_id), [])
        count = 0
        for event in list(waiters):
            event.set()
            count += 1
        return count

    def notify_many(self, approval_ids: Iterable[str]) -> int:
        count = 0
        for approval_id in approval_ids:
            if approval_id:
                count += self.notify(str(approval_id))
        return count

    def waiter_count(self, approval_id: str) -> int:
        return len(self._waiters.get(str(approval_id), []))

    def clear(self) -> None:
        """丢弃全部等待记录（仅测试/进程收尾用；不改变持久审批状态）。"""
        self._waiters.clear()


_HUB = ApprovalDecisionHub()


def get_approval_hub() -> ApprovalDecisionHub:
    return _HUB


__all__ = [
    "ApprovalDecisionHub",
    "get_approval_hub",
]
