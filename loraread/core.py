"""Wires the components together. One instance per process."""
from __future__ import annotations

import logging

from .config import resolve
from .db import Database, Settings
from .dispatcher import ReplyDispatcher
from .events import EventBus
from .health import LinkTester
from .modes import ModeManager
from .radio import RadioManager

log = logging.getLogger(__name__)


class LoRaRead:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.bus = EventBus()
        self.db = Database(resolve(cfg["storage"]["db_path"]))
        self.export_dir = resolve(cfg["storage"]["export_dir"])
        self.settings = Settings(self.db)
        self.modes = ModeManager(
            self.bus,
            idle_timeout_s=cfg["manual"]["idle_timeout_s"],
            auto_mode=self.settings.get("auto_mode"),
            on_auto_mode_change=lambda m: self.settings.set("auto_mode", m),
        )
        if cfg.get("demo"):
            from .demo import DemoRadio   # simulated mesh, never opens a serial port
            self.radio = DemoRadio(cfg, self.db, self.bus)
        else:
            self.radio = RadioManager(cfg, self.db, self.bus)
        self.dispatcher = ReplyDispatcher(self.db, self.settings, self.modes, self.radio, bus=self.bus)
        self.radio.processor.on_dm = self.dispatcher.on_dm
        self.probes = LinkTester(self.db, self.settings, self.bus, self.radio)
        self.radio.probe_handler = self.probes.on_routing
        self.radio.processor.on_traceroute = self.probes.on_traceroute
        from .netstatus import NetworkStatus
        self.netstatus = NetworkStatus(self.db, self.radio, self.probes, self.settings)
        self.dispatcher.netstatus = self.netstatus

    def start(self) -> None:
        self.modes.start()
        self.radio.start()
        self.probes.start()

    def stop(self) -> None:
        self.probes.stop()
        self.modes.stop()
        self.radio.stop()

    def home(self) -> tuple[float, float] | None:
        """Reference point for distances: configured home, else this radio's own reported position."""
        lat, lon = self.settings.get("home_lat"), self.settings.get("home_lon")
        if lat is not None and lon is not None:
            return float(lat), float(lon)
        if self.radio.my_id:
            n = self.db.get_node(self.radio.my_id)
            if n and n.get("lat") is not None:
                return n["lat"], n["lon"]
        return None
