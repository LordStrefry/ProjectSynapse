"""Tiny thread-safe publish/subscribe bus used to push live updates to connected UIs (SSE)."""

from __future__ import annotations

import queue
import threading
import time
from typing import Any


class EventBus:
    def __init__(self, max_queue: int = 500):
        self._subscribers: dict[int, queue.Queue] = {}
        self._lock = threading.Lock()
        self._next = 0
        self._max_queue = max_queue
        self.recent: list[dict] = []

    def subscribe(self) -> tuple[int, queue.Queue]:
        with self._lock:
            self._next += 1
            q: queue.Queue = queue.Queue(maxsize=self._max_queue)
            self._subscribers[self._next] = q
            return self._next, q

    def unsubscribe(self, token: int) -> None:
        with self._lock:
            self._subscribers.pop(token, None)

    def publish(self, kind: str, data: Any = None) -> None:
        event = {"kind": kind, "data": data, "ts": time.time()}
        with self._lock:
            self.recent.append(event)
            if len(self.recent) > 200:
                del self.recent[:-200]
            subscribers = list(self._subscribers.values())
        for q in subscribers:
            try:
                q.put_nowait(event)
            except queue.Full:  # slow consumer: drop the oldest event
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except queue.Empty:
                    pass
