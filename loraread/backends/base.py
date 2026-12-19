"""What every radio backend shares: connect/reconnect, the watchdog, coverage gaps, port release and a single
rate-limited send queue. A backend for a network fills in the hooks at the bottom of the class."""
from __future__ import annotations

import logging
import queue
import threading
import time
from concurrent.futures import Future
from typing import Any, Callable

from ..db import Database
from ..events import EventBus

log = logging.getLogger(__name__)

# USB vendor IDs of common LoRa boards' USB-serial bridges. Heltec V3 uses a Silicon Labs CP2102 (0x10C4).
KNOWN_VIDS = {
    0x10C4: "Silicon Labs CP210x",
    0x1A86: "WCH CH34x",
    0x303A: "Espressif native USB",
    0x239A: "Adafruit / nRF52",
    0x0403: "FTDI",
    0x2E8A: "Raspberry Pi RP2040",
}


def list_serial_ports() -> list[dict]:
    from serial.tools import list_ports

    out = []
    for p in list_ports.comports():
        out.append({
            "device": p.device, "description": p.description, "vid": p.vid, "pid": p.pid,
            "likely_meshtastic": p.vid in KNOWN_VIDS, "chip": KNOWN_VIDS.get(p.vid),
        })
    return out


def detect_port() -> str | None:
    likely = [p["device"] for p in list_serial_ports() if p["likely_meshtastic"]]
    return likely[0] if likely else None


class RadioBackend:
    network = "meshtastic"
    max_text_bytes = 200
    capabilities: dict[str, bool] = {}
    no_device_message = "No radio found. Plug it in over USB."

    def __init__(self, cfg: dict, db: Database, bus: EventBus) -> None:
        self.cfg = cfg
        self.db = db
        self.bus = bus
        self.iface = None
        self.my_id: str | None = None
        self.my_num: int | None = None
        self.port: str | None = None
        self.state = "starting"       # starting | no_device | connecting | connected | error | paused | disabled
        self.error: str | None = None
        self.connected_at: float | None = None
        self.processor: Any = None
        self._jobs: queue.Queue = queue.Queue()
        self._lost = threading.Event()
        self._stop = threading.Event()
        self._paused = threading.Event()   # port released on purpose (e.g. to flash firmware)
        self._last_tx = 0.0
        self._send_interval = float(cfg["radio"].get("send_interval_s", 3.0))
        self.probe_handler: Callable[..., bool] | None = None  # set by core: LinkTester.on_routing
        # set by core: looks at the port before we connect. Returns None to go ahead, else why not.
        self.port_check: Callable[["RadioBackend", str], str | None] | None = None
        self.last_rx: float | None = None          # wall time of the last packet from the radio
        self._gap_start: float | None = None       # when we last lost the radio (for coverage-gap records)
        self._gap_reason = ""
        self._sleep_gap_s = float(cfg["radio"].get("sleep_detect_s", 30))
        self._stale_s = float(cfg["radio"].get("stale_link_s", 600))
        self._threads: list[threading.Thread] = []

    # ---- lifecycle -------------------------------------------------------
    def start(self) -> None:
        self._start_thread(self._connect_loop, "radio-connect")
        self._start_thread(self._send_loop, "radio-send")

    def _start_thread(self, target: Callable[[], None], name: str) -> None:
        t = threading.Thread(target=target, name=name, daemon=True)
        t.start()
        self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        self._lost.set()
        self._close()

    def join(self, timeout: float = 15) -> None:
        """Wait for the connect and send threads to end, so the serial port is free for another backend."""
        end = time.monotonic() + timeout
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(max(0.0, end - time.monotonic()))

    def release(self, paused: bool = True) -> dict:
        """Let go of the serial port (so a flasher or a command-line tool can use it), or take it back."""
        if paused:
            self._paused.set()
            self._lost.set()          # ends the watchdog; the connect loop then closes the port and waits
        else:
            self._paused.clear()
        return self.status()

    def _set_state(self, state: str, error: str | None = None) -> None:
        changed = (state, error) != (self.state, self.error)
        self.state, self.error = state, error
        if changed:
            log.info("radio state: %s%s", state, f" ({error})" if error else "")
            self.bus.publish("radio", self.status())

    def _close(self) -> None:
        iface, self.iface = self.iface, None
        if iface is not None:
            try:
                iface.close()
            except Exception:
                pass

    def _connect_loop(self) -> None:
        backoff = 2.0
        max_backoff = float(self.cfg["radio"].get("reconnect_max_s", 30))
        if str(self.cfg["radio"].get("port", "")).lower() in ("none", "off", "disabled"):
            self._set_state("disabled", "Radio disabled (radio.port = \"none\")")
            return
        while not self._stop.is_set():
            if self._paused.is_set():
                self._set_state("paused", "Serial port released (for flashing). Press Reconnect when done.")
                while self._paused.is_set() and not self._stop.wait(1):
                    pass
                continue
            port = self.cfg["radio"].get("port") or detect_port()
            if not port:
                self._set_state("no_device", self.no_device_message)
                self._stop.wait(min(backoff, 5))
                continue
            self.port = port
            self._set_state("connecting")
            self._lost.clear()
            if self.port_check:
                why_not = self.port_check(self, port)
                if self._stop.is_set():      # the board runs other firmware: this backend is being replaced
                    return
                if why_not:
                    self._set_state("error", why_not)
                    self._stop.wait(backoff)
                    backoff = min(max_backoff, backoff * 2)
                    continue
            try:
                self._open(port)
                self._after_connect()
                backoff = 2.0
            except BaseException as e:  # meshtastic may raise SystemExit via our_exit()
                if isinstance(e, KeyboardInterrupt):
                    raise
                self._close()
                msg = str(e) or e.__class__.__name__
                if "PermissionError" in msg or "Access is denied" in msg or "Resource busy" in msg:
                    msg = f"{port} is busy - close the other app, web client or serial monitor using it."
                self._set_state("error", msg)
                self._stop.wait(backoff)
                backoff = min(max_backoff, backoff * 2)
                continue
            # connected: watchdog until lost or stopped
            reason = self._watch()
            self._gap_start = self._gap_start or time.time()
            self._gap_reason = self._gap_reason or reason
            self._close()
            self.my_id = None
            self.connected_at = None
            if self._paused.is_set():
                self._gap_reason = "serial port released (flashing / other app)"
            elif not self._stop.is_set():
                self._set_state("connecting", "connection lost, retrying")
                self._stop.wait(2)

    def _watch(self) -> str:
        """Block while connected. Returns why the link ended.

        Detects (a) the host PC sleeping/suspending - the radio keeps receiving and even ACKs DMs, but
        nothing reaches us - and (b) a silent serial stall. Either way we reconnect and record a coverage gap."""
        last_tick = time.time()
        while not self._stop.is_set():
            if self._lost.wait(2):
                return "radio disconnected / rebooted"
            if self.iface is None:
                return "interface closed"
            now = time.time()
            if now - last_tick > self._sleep_gap_s:
                self._gap_start, self._gap_reason = last_tick, "host PC was asleep / suspended"
                log.warning("host sleep detected (%.0f s) - reconnecting radio", now - last_tick)
                return self._gap_reason
            last_tick = now
            ref = self.last_rx or self.connected_at or now
            if now - ref > self._stale_s:
                if self._alive_check():     # quiet mesh, but the radio still answers
                    self.last_rx = now
                    continue
                self._gap_start, self._gap_reason = ref, f"no data from radio for {int(now - ref)} s"
                log.warning("radio link stale (%.0f s without packets) - reconnecting", now - ref)
                return self._gap_reason
        return "stopped"

    def _record_gap(self) -> None:
        if self._gap_start is None:
            return
        start, reason = self._gap_start, self._gap_reason or "disconnected"
        self._gap_start, self._gap_reason = None, ""
        end = time.time()
        if end - start < 5:
            return
        gid = self.db.add_gap(start, end, reason)
        log.warning("coverage gap %.0f s (%s) - messages sent to this node during it may not be logged",
                    end - start, reason)
        self.bus.publish("gap", {"id": gid, "start": start, "end": end, "reason": reason})

    def _mark_self(self) -> None:
        if self.my_id:
            self.db.execute("UPDATE nodes SET is_self=0 WHERE node_id<>?", (self.my_id,))
            self.db.upsert_node(self.my_id, is_self=1, last_seen=time.time())

    # ---- send queue ------------------------------------------------------
    def submit(self, fn: Callable[[Any], Any], tx: bool = False) -> Future:
        """Run fn(iface) on the single radio worker thread. tx=True applies the airtime rate limit."""
        fut: Future = Future()
        self._jobs.put((fn, fut, tx))
        return fut

    def _send_loop(self) -> None:
        while not self._stop.is_set():
            try:
                fn, fut, tx = self._jobs.get(timeout=1)
            except queue.Empty:
                continue
            # wait for a connection (up to 5 min) rather than dropping queued messages
            deadline = time.time() + 300
            while self.iface is None and not self._stop.is_set() and time.time() < deadline:
                time.sleep(1)
            if self.iface is None:
                fut.set_exception(RuntimeError("radio not connected"))
                continue
            if tx:
                wait = self._send_interval - (time.time() - self._last_tx)
                if wait > 0:
                    time.sleep(wait)
            try:
                result = fn(self.iface)
                fut.set_result(result)
            except BaseException as e:
                if isinstance(e, KeyboardInterrupt):
                    raise
                log.exception("radio job failed")
                fut.set_exception(e if isinstance(e, Exception) else RuntimeError(str(e)))
            finally:
                if tx:
                    self._last_tx = time.time()

    def send_text(self, text: str, dest: str = "^all", channel: int = 0, source: str = "manual",
                  reply_to: int | None = None) -> int:
        """Queue a text. Returns the messages-table row id immediately; status updates arrive as events."""
        text = text.strip()
        if not text:
            raise ValueError("empty message")
        if len(text.encode("utf-8")) > self.max_text_bytes:
            raise ValueError(f"message is longer than {self.max_text_bytes} bytes")
        is_dm = dest not in ("^all", None, "")
        dest = dest if is_dm else "^all"
        row = dict(packet_id=None, rx_time=time.time(), direction="out", from_id=self.my_id, to_id=dest,
                   channel=int(channel), is_dm=int(is_dm), text=text, status="queued", source=source,
                   reply_to=reply_to)
        msg_id = self.db.insert_message(**row)
        row["id"] = msg_id
        self.bus.publish("message", row)

        def job(iface):
            pid = self._transmit(iface, msg_id, text, dest, int(channel), reply_to)
            self.db.update_message(msg_id, packet_id=pid, status="sent", from_id=self.my_id, rx_time=time.time())
            self.bus.publish("message_status", {"id": msg_id, "status": "sent"})
            return pid

        fut = self.submit(job, tx=True)

        def done(f: Future) -> None:
            if f.exception():
                self.db.update_message(msg_id, status=f"failed:{f.exception()}")
                self.bus.publish("message_status", {"id": msg_id, "status": "failed"})

        fut.add_done_callback(done)
        return msg_id

    # ---- status ----------------------------------------------------------
    def status(self) -> dict:
        s: dict[str, Any] = {
            "state": self.state, "error": self.error, "port": self.port, "my_id": self.my_id,
            "connected_at": self.connected_at, "queue": self._jobs.qsize(), "last_rx": self.last_rx,
            "network": self.network, "capabilities": dict(self.capabilities), "max_text_bytes": self.max_text_bytes,
        }
        iface = self.iface
        if iface is not None and self.state == "connected":
            try:
                s.update(self._device_status(iface))
            except Exception:
                pass
        return s

    # ---- hooks for a backend ---------------------------------------------
    def _open(self, port: str) -> None:
        """Open the port and set self.iface."""
        raise NotImplementedError

    def _after_connect(self) -> None:
        """Set my_id, read what the radio knows, call _record_gap(), then _set_state("connected")."""
        raise NotImplementedError

    def _transmit(self, iface: Any, msg_id: int, text: str, dest: str, channel: int,
                  reply_to: int | None) -> int | None:
        """Send a text and return its packet id (used to match the delivery ACK)."""
        raise NotImplementedError

    def _device_status(self, iface: Any) -> dict:
        return {}

    def _alive_check(self) -> bool:
        return False
