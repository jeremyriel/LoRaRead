"""Tiny thread-safe in-process event bus. Radio threads publish; the web layer forwards to websockets."""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

log = logging.getLogger(__name__)
Listener = Callable[[dict], None]


class EventBus:
    def __init__(self) -> None:
        self._listeners: list[Listener] = []
        self._lock = threading.Lock()

    def subscribe(self, fn: Listener) -> Callable[[], None]:
        with self._lock:
            self._listeners.append(fn)

        def unsubscribe() -> None:
            with self._lock:
                if fn in self._listeners:
                    self._listeners.remove(fn)

        return unsubscribe

    def publish(self, type_: str, data: Any = None) -> None:
        evt = {"type": type_, "time": time.time(), "data": data}
        with self._lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(evt)
            except Exception:  # never let a listener break the radio thread
                log.exception("event listener failed")
