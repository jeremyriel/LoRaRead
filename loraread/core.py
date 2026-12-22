"""Wires the components together.

A `Stack` is everything belonging to one mesh network: its own database, settings, radio, replies and link checks.
`LoRaRead` runs one stack per network at the same time (Meshtastic and MeshCore). A shared `PortAllocator` decides
which USB board each radio opens, by asking each board what firmware it runs.
"""
from __future__ import annotations

import logging

from .backends import NETWORKS
from .config import resolve
from .db import Database, Settings
from .dispatcher import ReplyDispatcher
from .backends.ports import PortAllocator
from .events import EventBus, NetBus
from .health import LinkTester
from .modes import ModeManager
from .netstatus import NetworkStatus
from .radio import RadioManager

log = logging.getLogger(__name__)

# copied into a new network's database once, so you don't have to set everything up twice
SHARED_SETTINGS = ("home_lat", "home_lon", "home_alt", "auto_mode", "canned_phrases", "reply_cooldown_s",
                   "reply_filter", "offline_alert_min", "low_battery_pct", "status_commands", "llm_status_context",
                   "ollama_host", "ollama_model", "ollama_system_prompt", "ollama_history", "ollama_timeout_s",
                   "ollama_history_max_age_min")


def db_path(cfg: dict, network: str):
    key = "meshcore_db_path" if network == "meshcore" else "db_path"
    return resolve(cfg["storage"][key])


def settings_defaults(network: str) -> dict:
    if network != "meshcore":
        return {}
    prompt = Settings.DEFAULTS["ollama_system_prompt"].replace("Meshtastic radio mesh", "MeshCore radio mesh")
    return {"ollama_system_prompt": prompt}


def seed_settings(source_path, target: Settings) -> None:
    source = Database(source_path)
    try:
        for row in source.query("SELECT key, value FROM app_settings"):
            if row["key"] in SHARED_SETTINGS:
                value = row["value"].replace("Meshtastic radio mesh", "MeshCore radio mesh")
                target.db.execute("INSERT OR IGNORE INTO app_settings(key,value) VALUES(?,?)", (row["key"], value))
    finally:
        source.close()


def make_radio(network: str, cfg: dict, db: Database, bus):
    if network == "meshcore":
        if cfg.get("demo"):
            from .demo_meshcore import DemoMeshCoreRadio   # simulated mesh, never opens a serial port
            return DemoMeshCoreRadio(cfg, db, bus)
        from .backends.meshcore.radio import MeshCoreRadio
        return MeshCoreRadio(cfg, db, bus)
    if cfg.get("demo"):
        from .demo import DemoRadio
        return DemoRadio(cfg, db, bus)
    return RadioManager(cfg, db, bus)


class Stack:
    def __init__(self, network: str, cfg: dict, bus: EventBus, ports=None, shared: Settings | None = None) -> None:
        self.network = network
        self.cfg = cfg
        self.bus = NetBus(bus, network)
        path = db_path(cfg, network)
        fresh = not path.exists()
        self.db = Database(path)
        self.settings = Settings(self.db, settings_defaults(network), shared=shared)
        other = db_path(cfg, "meshtastic")
        if fresh and network != "meshtastic" and not cfg.get("demo") and other.exists():
            seed_settings(other, self.settings)
        self.modes = ModeManager(
            self.bus,
            idle_timeout_s=cfg["manual"]["idle_timeout_s"],
            auto_mode=self.settings.get("auto_mode"),
            on_auto_mode_change=lambda m: self.settings.set("auto_mode", m),
        )
        self.radio = make_radio(network, cfg, self.db, self.bus)
        self.radio.settings = self.settings
        if ports is not None:
            self.radio.ports = ports
        self.dispatcher = ReplyDispatcher(self.db, self.settings, self.modes, self.radio, bus=self.bus)
        self.radio.processor.on_dm = self.dispatcher.on_dm
        self.probes = LinkTester(self.db, self.settings, self.bus, self.radio)
        self.radio.probe_handler = self.probes.on_routing
        self.radio.processor.on_traceroute = self.probes.on_traceroute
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


def enabled_networks(cfg: dict) -> list[str]:
    """[radio] networks = [...] picks which radios run (default both). An older `firmware = "x"` means just x."""
    wanted = cfg["radio"].get("networks")
    if wanted is None:
        firmware = str(cfg["radio"].get("firmware", "auto")).lower()
        wanted = [firmware] if firmware in NETWORKS else list(NETWORKS)
    out = [n for n in NETWORKS if n in [str(w).lower() for w in wanted]]
    return out or ["meshtastic"]


class LoRaRead:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.bus = EventBus()
        self.export_dir = resolve(cfg["storage"]["export_dir"])
        self.ports = PortAllocator(cfg)
        self.stacks: dict[str, Stack] = {}
        shared: Settings | None = None
        nets = enabled_networks(cfg)
        if "meshtastic" not in nets:          # the shared settings still live in the Meshtastic database
            shared = Settings(Database(db_path(cfg, "meshtastic")))
        for net in nets:
            stack = Stack(net, cfg, self.bus, self.ports, shared)
            if net == "meshtastic":
                shared = stack.settings
            self.stacks[net] = stack
        self.stack = self.stacks[nets[0]]        # the default for callers that don't say which network

    # the default network's parts, for callers that don't say which network
    db = property(lambda self: self.stack.db)
    settings = property(lambda self: self.stack.settings)
    modes = property(lambda self: self.stack.modes)
    radio = property(lambda self: self.stack.radio)
    dispatcher = property(lambda self: self.stack.dispatcher)
    probes = property(lambda self: self.stack.probes)
    netstatus = property(lambda self: self.stack.netstatus)
    network = property(lambda self: self.stack.network)

    def get(self, network: str) -> Stack | None:
        return self.stacks.get(network)

    def release_ports(self, paused: bool) -> dict:
        """Flashing: let go of every radio's port and stop asking ports anything, or take them all back."""
        if paused:
            self.ports.pause(True)
        for stack in self.stacks.values():
            stack.radio.release(paused)
        if not paused:
            self.ports.pause(False)
        return {net: st.radio.status() for net, st in self.stacks.items()}

    # ---- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        for stack in self.stacks.values():
            stack.start()

    def stop(self) -> None:
        for stack in self.stacks.values():
            stack.stop()

    def home(self) -> tuple[float, float] | None:
        return self.stack.home()
