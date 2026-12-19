"""Wires the components together.

A `Stack` is everything belonging to one mesh network: its own database, settings, radio, replies and link checks.
`LoRaRead` runs one stack at a time and replaces it when the connected board turns out to run other firmware.
(Running two networks at once later means holding two stacks.)
"""
from __future__ import annotations

import logging
import threading

from .backends import NETWORK_NAMES, NETWORKS
from .config import resolve
from .db import Database, Settings
from .dispatcher import ReplyDispatcher
from .events import EventBus
from .health import LinkTester
from .modes import ModeManager
from .netstatus import NetworkStatus
from .radio import RadioManager

log = logging.getLogger(__name__)

REPEATER_HINT = ("This board runs MeshCore repeater or room server firmware. Flash the USB companion build "
                 "to use it as the base station, or set this one up under Flash > Set up a new MeshCore repeater.")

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


def make_radio(network: str, cfg: dict, db: Database, bus: EventBus):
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
    def __init__(self, network: str, cfg: dict, bus: EventBus) -> None:
        self.network = network
        path = db_path(cfg, network)
        fresh = not path.exists()
        self.db = Database(path)
        self.settings = Settings(self.db, settings_defaults(network))
        other = db_path(cfg, "meshtastic")
        if fresh and network != "meshtastic" and not cfg.get("demo") and other.exists():
            seed_settings(other, self.settings)
        self.modes = ModeManager(
            bus,
            idle_timeout_s=cfg["manual"]["idle_timeout_s"],
            auto_mode=self.settings.get("auto_mode"),
            on_auto_mode_change=lambda m: self.settings.set("auto_mode", m),
        )
        self.radio = make_radio(network, cfg, self.db, bus)
        self.radio.settings = self.settings
        self.dispatcher = ReplyDispatcher(self.db, self.settings, self.modes, self.radio, bus=bus)
        self.radio.processor.on_dm = self.dispatcher.on_dm
        self.probes = LinkTester(self.db, self.settings, bus, self.radio)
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


class LoRaRead:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.bus = EventBus()
        self.export_dir = resolve(cfg["storage"]["export_dir"])
        self._lock = threading.Lock()
        self._running = False
        self.stack = self._build(self._initial_network())

    # everything per-network is read through the current stack
    db = property(lambda self: self.stack.db)
    settings = property(lambda self: self.stack.settings)
    modes = property(lambda self: self.stack.modes)
    radio = property(lambda self: self.stack.radio)
    dispatcher = property(lambda self: self.stack.dispatcher)
    probes = property(lambda self: self.stack.probes)
    netstatus = property(lambda self: self.stack.netstatus)
    network = property(lambda self: self.stack.network)

    # ---- which network ----------------------------------------------------
    def _memory_file(self):
        return db_path(self.cfg, "meshtastic").parent / "last_network"

    def _initial_network(self) -> str:
        wanted = str(self.cfg["radio"].get("firmware", "auto")).lower()
        if wanted in NETWORKS:
            return wanted
        if self.cfg.get("demo"):
            return "meshtastic"
        try:
            last = self._memory_file().read_text(encoding="utf-8").strip()
        except OSError:
            last = ""
        return last if last in NETWORKS else "meshtastic"

    def _build(self, network: str) -> Stack:
        stack = Stack(network, self.cfg, self.bus)
        auto = str(self.cfg["radio"].get("firmware", "auto")).lower() not in NETWORKS
        if auto and not self.cfg.get("demo"):
            stack.radio.port_check = self._check_port
        return stack

    def _check_port(self, radio, port: str) -> str | None:
        """Called by the radio before it connects. Only a positive identification of other firmware switches."""
        from .backends.detect import detect_firmware

        try:
            found = detect_firmware(port, wait_s=3.0)
        except Exception as e:           # busy or gone: let the normal connect report it
            log.debug("could not ask %s what it runs: %s", port, e)
            return None
        if found == "repeater":
            return REPEATER_HINT
        if found in NETWORKS and found != radio.network:
            log.info("the board on %s runs %s firmware - switching", port, NETWORK_NAMES[found])
            radio._stop.set()
            threading.Thread(target=self.switch, args=(found,), name="network-switch", daemon=True).start()
            return "switching"
        return None

    def switch(self, network: str) -> None:
        with self._lock:
            old = self.stack
            if old.network == network:
                return
            old.stop()
            old.radio.join()                       # the port must be free before the new radio opens it
            new = self._build(network)
            self.stack = new
            if self._running:
                new.start()
        try:
            self._memory_file().write_text(network, encoding="utf-8")
        except OSError:
            log.warning("could not remember the network", exc_info=True)
        self.bus.publish("network", {"network": network, "name": NETWORK_NAMES[network]})

    # ---- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        self._running = True
        self.stack.start()

    def stop(self) -> None:
        self._running = False
        self.stack.stop()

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
