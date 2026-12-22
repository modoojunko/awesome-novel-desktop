"""c-agent-client-sync 2.4：进程内暂态事件总线（不落库、不进 durable 游标）。

模型 token / thinking / 工具过程只存在于**当前进程**的运行期流里：

- executor / RunContext 调用 :func:`publish_transient_frame` 把帧提交到本进程
  单例 :class:`TransientBus`；本模块不写数据库、不分配 ``session_seq``。
- follow SSE 用 :meth:`TransientBus.subscribe` 订阅（按 ``session_id`` 等过滤），
  断线只关闭 :class:`TransientSubscription`。订阅/退订都不改 run/queue/terminal。
- 进程退出或重启后，未消费的暂态帧自然丢失；durable settlement 仍由
  ``agent_events`` / ``agent_messages`` / ``agent_attempts`` 负责。

帧契约（也见 ``agent_sync_contract.transient_frame``）::

    {
      "kind": "transient",          # SSE event 名同值
      "type": "assistant.thinking" | "assistant.text_delta" |
              "tool.call" | "tool.step_started" | "tool.step_finished",
      "phase": "thinking" | "text" | "tool",
      "session_id": "...",
      "run_id": "...",
      "attempt_id": "..." | None,
      "message_id": "..." | None,   # 已知时才填（assistant token 在 settlement 前未知）
      "seq": 1,                     # run 内单一单调序号（不是 durable 游标）
      "offset": 0,                  # attempt 内该流已交付的字符 offset（tool 为 0）
      "payload": {"text": "..."},   # 与旧 durable 事件 payload 兼容
      "durable": False,
      "cursor": None,               # 暂态帧永远没有可保存的 durable 游标
      "created_at": "...",
      "user_id": "...", "novel_id": "...", "thread_key": "..."
    }

背压策略
--------

每个订阅者一条**有界**队列（默认 :data:`DEFAULT_SUBSCRIBER_QUEUE_SIZE`）。
:meth:`TransientBus.publish` 是同步、非阻塞的：队列满时**丢弃该订阅者最旧的
帧**并累加 ``dropped``（drop-oldest / latest-wins），绝不等待消费者，因此慢订阅者
不会阻塞模型执行，也不会影响其它订阅者。帧里的 ``offset``/``type`` 足以让客户端
发现缺口；真正的恢复依据是重连后的 snapshot（active_attempt 前缀）+ durable
事件游标，暂态帧不承诺恰好一次。``TransientSubscription.dropped`` 暴露被丢弃数，
``drain()`` / ``get()`` 只返回仍在队列中的帧。
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Self

#: 每个订阅者的默认有界队列长度。
DEFAULT_SUBSCRIBER_QUEUE_SIZE = 256

#: 单次 drain 的默认上限（防止一个热点会话饿死 durable 轮询/心跳）。
DEFAULT_DRAIN_LIMIT = 200


def _now_iso() -> str:
    return datetime.now(UTC).replace(tzinfo=None).isoformat()


class TransientSubscription:
    """一个订阅者的有界帧队列；不是 durable 游标，关闭后不再收帧。"""

    def __init__(
        self,
        bus: TransientBus,
        *,
        session_id: str | None = None,
        run_id: str | None = None,
        user_id: str | None = None,
        novel_id: str | None = None,
        thread_key: str | None = None,
        maxsize: int = DEFAULT_SUBSCRIBER_QUEUE_SIZE,
    ) -> None:
        if maxsize <= 0:
            raise ValueError("maxsize 必须为正整数")
        self._bus = bus
        self.session_id = session_id
        self.run_id = run_id
        self.user_id = user_id
        self.novel_id = novel_id
        self.thread_key = thread_key
        self.maxsize = int(maxsize)
        self._queue: deque[dict[str, Any]] = deque()
        self._lock = threading.Lock()
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False
        self.dropped = 0
        self.received = 0

    # ── 生命周期 ────────────────────────────────────────────────────
    @property
    def closed(self) -> bool:
        return self._closed

    def matches(self, frame: Mapping[str, Any]) -> bool:
        for key, expected in (
            ("session_id", self.session_id),
            ("run_id", self.run_id),
            ("user_id", self.user_id),
            ("novel_id", self.novel_id),
            ("thread_key", self.thread_key),
        ):
            if expected is not None and frame.get(key) != expected:
                return False
        return True

    def close(self) -> None:
        """退订并清空队列；幂等。不触碰 run/queue/终端。"""
        if self._closed:
            return
        self._closed = True
        with self._lock:
            self._queue.clear()
        self._bus.unsubscribe(self)
        self._notify_local()

    # ── 入队（publish 路径，必须同步非阻塞） ─────────────────────────
    def _offer(self, frame: dict[str, Any]) -> None:
        with self._lock:
            if self._closed:
                return
            overflow = len(self._queue) - self.maxsize + 1
            if overflow > 0:
                for _ in range(overflow):
                    self._queue.popleft()
                self.dropped += overflow
            self._queue.append(frame)
            self.received += 1
        self._notify_local()

    def _notify_local(self) -> None:
        """唤醒消费者；跨线程 publish 时调度到订阅者所在事件循环。"""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        if running is loop:
            with self._lock:
                if self._wake is not None and self._queue:
                    self._wake.set()
            return

        def _set() -> None:
            with self._lock:
                if self._wake is not None and self._queue:
                    self._wake.set()

        try:
            loop.call_soon_threadsafe(_set)
        except RuntimeError:  # 事件循环已关闭：帧自然丢失
            pass

    # ── 消费路径 ────────────────────────────────────────────────────
    def _ensure_event(self) -> asyncio.Event:
        if self._wake is None:
            self._wake = asyncio.Event()
            self._loop = asyncio.get_running_loop()
        return self._wake

    def drain(self, limit: int | None = DEFAULT_DRAIN_LIMIT) -> list[dict[str, Any]]:
        """非阻塞取出当前已有帧（最多 limit 条，None=全部）。"""
        if limit is not None and limit <= 0:
            raise ValueError("limit 必须为正整数或 None")
        out: list[dict[str, Any]] = []
        with self._lock:
            if self._closed:
                return out
            while self._queue and (limit is None or len(out) < limit):
                out.append(self._queue.popleft())
            if not self._queue and self._wake is not None:
                self._wake.clear()
        return out

    async def get(self, timeout: float | None = None) -> dict[str, Any] | None:
        """等下一条帧；超时返回 None。不消费任何 durable 游标。"""
        wake = self._ensure_event()
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + max(0.0, float(timeout))
        while True:
            with self._lock:
                if self._closed:
                    return None
                if self._queue:
                    frame = self._queue.popleft()
                    if not self._queue:
                        wake.clear()
                    return frame
                wake.clear()
            if deadline is None:
                await wake.wait()
            else:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return None
                try:
                    await asyncio.wait_for(wake.wait(), remaining)
                except TimeoutError:
                    return None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class TransientBus:
    """进程内多播总线：每个订阅者独立队列，publish 从不 await。"""

    def __init__(
        self,
        *,
        default_queue_size: int = DEFAULT_SUBSCRIBER_QUEUE_SIZE,
    ) -> None:
        if default_queue_size <= 0:
            raise ValueError("default_queue_size 必须为正整数")
        self.default_queue_size = int(default_queue_size)
        self._lock = threading.Lock()
        self._subscribers: list[TransientSubscription] = []

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def subscribe(
        self,
        *,
        session_id: str | None = None,
        run_id: str | None = None,
        user_id: str | None = None,
        novel_id: str | None = None,
        thread_key: str | None = None,
        maxsize: int | None = None,
    ) -> TransientSubscription:
        sub = TransientSubscription(
            self,
            session_id=session_id,
            run_id=run_id,
            user_id=user_id,
            novel_id=novel_id,
            thread_key=thread_key,
            maxsize=self.default_queue_size if maxsize is None else maxsize,
        )
        with self._lock:
            self._subscribers.append(sub)
        return sub

    def unsubscribe(self, subscription: TransientSubscription) -> None:
        with self._lock:
            try:
                self._subscribers.remove(subscription)
            except ValueError:
                return

    def publish(self, frame: Mapping[str, Any]) -> dict[str, Any]:
        """同步广播一条暂态帧；不做 IO、不 await、不因慢订阅者阻塞。"""
        payload = dict(frame)
        payload.setdefault("kind", "transient")
        payload.setdefault("durable", False)
        payload.setdefault("cursor", None)
        payload.setdefault("created_at", _now_iso())
        with self._lock:
            subscribers = [
                sub
                for sub in self._subscribers
                if not sub.closed and sub.matches(payload)
            ]
        for sub in subscribers:
            sub._offer(payload)
        return payload

    def close_all(self) -> None:
        with self._lock:
            subscribers = list(self._subscribers)
        for sub in subscribers:
            sub.close()


_DEFAULT_BUS = TransientBus()


def get_transient_bus() -> TransientBus:
    """当前进程的暂态总线单例。"""
    return _DEFAULT_BUS


def reset_transient_bus(*, default_queue_size: int | None = None) -> TransientBus:
    """替换进程单例（测试/嵌入方可调用）；旧订阅者被关闭。"""
    global _DEFAULT_BUS
    try:
        _DEFAULT_BUS.close_all()
    except Exception:  # noqa: BLE001 - 清理旧总线失败不阻塞替换
        pass
    _DEFAULT_BUS = TransientBus(
        default_queue_size=(
            DEFAULT_SUBSCRIBER_QUEUE_SIZE
            if default_queue_size is None
            else default_queue_size
        )
    )
    return _DEFAULT_BUS


__all__ = [
    "DEFAULT_DRAIN_LIMIT",
    "DEFAULT_SUBSCRIBER_QUEUE_SIZE",
    "TransientBus",
    "TransientSubscription",
    "get_transient_bus",
    "reset_transient_bus",
]
