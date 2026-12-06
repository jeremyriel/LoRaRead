"""Operating mode state machine.

auto_mode : what happens to incoming DMs when nobody is driving -> "auto" (canned), "llm", "off" (log only)
manual    : a human has taken over from the web UI; automatic replies pause. Reverts after idle timeout.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from .events import EventBus

AUTO_MODES = ("auto", "llm", "off")


class ModeManager:
    def __init__(self, bus: EventBus, idle_timeout_s: float = 600, auto_mode: str = "auto",
                 clock: Callable[[], float] = time.monotonic,
                 on_auto_mode_change: Callable[[str], None] | None = None) -> None:
        self.bus = bus
        self.idle_timeout_s = float(idle_timeout_s)
        self.auto_mode = auto_mode if auto_mode in AUTO_MODES else "auto"
        self.manual = False
        self._clock = clock
        self._last_activity = clock()
        self._lock = threading.Lock()
        self._on_auto_mode_change = on_auto_mode_change
        self._stop = threading.Event()

    # ---- state -----------------------------------------------------------
    @property
    def effective(self) -> str:
        return "manual" if self.manual else self.auto_mode

    def remaining_s(self) -> float | None:
        if not self.manual:
            return None
        return max(0.0, self.idle_timeout_s - (self._clock() - self._last_activity))

    def state(self) -> dict:
        return {
            "effective": self.effective,
            "manual": self.manual,
            "auto_mode": self.auto_mode,
            "idle_timeout_s": self.idle_timeout_s,
            "remaining_s": self.remaining_s(),
        }

    def _emit(self, reason: str) -> None:
        self.bus.publish("mode", {**self.state(), "reason": reason})

    # ---- transitions -----------------------------------------------------
    def enter_manual(self) -> dict:
        with self._lock:
            self.manual = True
            self._last_activity = self._clock()
        self._emit("manual_on")
        return self.state()

    def exit_manual(self, reason: str = "user") -> dict:
        with self._lock:
            was = self.manual
            self.manual = False
        if was:
            self._emit(f"manual_off:{reason}")
        return self.state()

    def touch(self) -> dict:
        """Any manual-mode activity (send, typing, heartbeat) resets the idle timer."""
        with self._lock:
            if self.manual:
                self._last_activity = self._clock()
        return self.state()

    def set_auto_mode(self, mode: str) -> dict:
        if mode not in AUTO_MODES:
            raise ValueError(f"auto_mode must be one of {AUTO_MODES}")
        with self._lock:
            self.auto_mode = mode
        if self._on_auto_mode_change:
            self._on_auto_mode_change(mode)
        self._emit("auto_mode")
        return self.state()

    def tick(self) -> bool:
        """Revert to automatic if manual mode has been idle too long. Returns True if it reverted."""
        rem = self.remaining_s()
        if rem is not None and rem <= 0:
            self.exit_manual("idle_timeout")
            return True
        return False

    # ---- background watcher ---------------------------------------------
    def start(self, interval: float = 1.0) -> None:
        def loop() -> None:
            while not self._stop.wait(interval):
                self.tick()

        threading.Thread(target=loop, name="mode-watch", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
