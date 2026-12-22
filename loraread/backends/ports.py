"""Which USB port belongs to which network, when a Meshtastic and a MeshCore board are plugged in at once.

Each radio asks `claim(network)` before it connects. A port fixed in config.toml (`meshtastic_port` /
`meshcore_port`) is always that network's. Otherwise every likely port no radio owns is asked what firmware it
runs (`detect.detect_firmware`), and the answer is remembered, so the other radio can pick it up without asking
again. A port that answers nothing, or is busy (a flasher has it), is asked again later. Ports running MeshCore
repeater firmware are listed in `repeater_ports` for the USB repeater setup, and never claimed.
"""
from __future__ import annotations

import contextlib
import logging
import threading
import time
from typing import Any, Callable

from . import NETWORKS
from .base import list_serial_ports
from .detect import detect_firmware

log = logging.getLogger(__name__)

RETRY_UNKNOWN_S = 20       # nothing recognised, or busy: ask again after this, doubling each time up to
RETRY_UNKNOWN_MAX_S = 300  # this (opening a port can reset a board, and a probe holds the port for seconds)
RETRY_REPEATER_S = 60      # a repeater on the desk rarely changes; don't keep poking its console
DISABLED = ("none", "off", "disabled")


class PortAllocator:
    def __init__(self, cfg: dict, detect: Callable[[str], str | None] | None = None,
                 lister: Callable[[], list[dict]] = list_serial_ports, clock: Callable[[], float] = time.monotonic):
        radio = cfg["radio"]
        self.fixed: dict[str, str] = {}
        for net in NETWORKS:
            port = str(radio.get(f"{net}_port") or "").strip()
            if port:
                self.fixed[net] = port
        # older configs: one `port`, with `firmware` saying which network it is (or "auto": ask it)
        legacy = str(radio.get("port") or "").strip()
        self.only: str | None = None
        if legacy and legacy.lower() not in DISABLED:
            firmware = str(radio.get("firmware", "auto")).lower()
            if firmware in NETWORKS:
                self.fixed.setdefault(firmware, legacy)
            else:
                self.only = legacy          # ask just this port
        # opening the port resets most ESP32 boards; give each question long enough for the board to boot
        self._detect = detect or (lambda port: detect_firmware(port, wait_s=5.0))
        self._list = lister
        self._clock = clock
        self._lock = threading.Lock()
        self.owner: dict[str, str] = {}                        # port -> network using it now
        self.found: dict[str, tuple[str | None, float]] = {}   # port -> (what it runs, when we asked)
        self._tries: dict[str, int] = {}                       # port -> answers of "nothing recognised" in a row
        self.paused = False      # ports released for flashing: ask no port anything until they are taken back

    # ---- for the radios -----------------------------------------------------
    def claim(self, network: str) -> str | None:
        """The port this network's radio should open now, or None (nothing for it yet)."""
        with self._lock:
            if self.paused:
                return None
            if network in self.fixed:
                port = self.fixed[network]
                self.owner[port] = network
                return port
            present = self._present()
            for port in list(self.found):
                if port not in present:
                    self.found.pop(port, None)
                    self._tries.pop(port, None)
            for port in present:
                if self.owner.get(port) == network:
                    return port
            for port in present:
                if port in self.owner or port in self.fixed.values():
                    continue
                what, when = self.found.get(port, (None, None))
                if what == network:
                    self.owner[port] = network
                    return port
                if what in NETWORKS:
                    continue                                    # the other radio's
                if when is not None:
                    tries = self._tries.get(port, 1)
                    wait = (RETRY_REPEATER_S if what == "repeater"
                            else min(RETRY_UNKNOWN_MAX_S, RETRY_UNKNOWN_S * 2 ** (tries - 1)))
                    if self._clock() - when < wait:
                        continue
                what = self._ask(port)
                if what == network:
                    self.owner[port] = network
                    return port
            return None

    def release(self, port: str | None, network: str) -> None:
        """The radio let go of the port (lost, unplugged, released for flashing). Ask it again next time: it
        may have been flashed with other firmware."""
        if not port:
            return
        with self._lock:
            if self.owner.get(port) == network:
                del self.owner[port]
            if port not in self.fixed.values():
                self.found.pop(port, None)
                self._tries.pop(port, None)

    def pause(self, paused: bool) -> None:
        """Flashing: stop asking ports anything (it would reset a board in boot mode and block the flasher)."""
        with self._lock:
            self.paused = paused
            if not paused:                # something was probably flashed: ask everything again
                for port in [p for p in self.found if p not in self.owner]:
                    self.found.pop(port, None)
                self._tries.clear()

    def hint(self, network: str) -> str | None:
        """Why there is no board for this network, when we know something useful."""
        if self.repeater_ports():
            return ("Only a MeshCore repeater is plugged in (" + ", ".join(self.repeater_ports()) + "). Set it up "
                    "under Flash > Set up a new MeshCore repeater, or plug in a board running the USB companion build.")
        return None

    @contextlib.contextmanager
    def hold(self, port: str):
        """Someone else (the USB repeater setup) is using `port`: no radio claims or probes ports meanwhile."""
        with self._lock:
            if port in self.owner:
                raise RuntimeError(f"{port} is in use by the {self.owner[port]} radio")
            yield

    # ---- for the web UI -----------------------------------------------------
    def repeater_ports(self) -> list[str]:
        return sorted(p for p, (what, _) in self.found.items() if what == "repeater")

    def status(self) -> dict:
        return {"paused": self.paused, "owner": dict(self.owner), "found": {p: w for p, (w, _) in self.found.items()},
                "fixed": dict(self.fixed), "repeater_ports": self.repeater_ports()}

    # ---- internals ------------------------------------------------------------
    def _present(self) -> list[str]:
        if self.only:
            return [self.only]
        try:
            ports = [p["device"] for p in self._list() if p.get("likely_meshtastic")]
        except Exception:
            log.debug("could not list serial ports", exc_info=True)
            return []
        return ports

    def _ask(self, port: str) -> str | None:
        try:
            what = self._detect(port)
        except Exception as e:           # busy (a flasher, another app) or gone
            log.debug("could not ask %s what it runs: %s", port, e)
            what = None
        self.found[port] = (what, self._clock())
        self._tries[port] = self._tries.get(port, 0) + 1 if what is None else 0
        if what:
            log.info("%s runs %s firmware", port, what)
        return what


class SinglePort:
    """Stand-in for tests and older callers: always the configured port, else the first likely one."""

    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg

    def claim(self, network: str) -> str | None:
        from .base import detect_port
        return self.cfg["radio"].get("port") or detect_port()

    def release(self, port: Any, network: str) -> None:
        pass

    def hint(self, network: str) -> str | None:
        return None
