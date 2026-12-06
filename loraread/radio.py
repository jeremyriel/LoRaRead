"""USB serial connection to the Meshtastic radio: detect, connect, reconnect, receive, and a single-threaded send queue."""
from __future__ import annotations

import logging
import queue
import threading
import time
from concurrent.futures import Future
from typing import Any, Callable

from .db import Database
from .events import EventBus
from .processor import PacketProcessor
from .responders.base import MAX_TEXT_BYTES

log = logging.getLogger(__name__)

# USB vendor IDs of common Meshtastic boards' USB-serial bridges.
# Heltec V3 uses a Silicon Labs CP2102 (0x10C4).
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


class RadioManager:
    def __init__(self, cfg: dict, db: Database, bus: EventBus) -> None:
        self.cfg = cfg
        self.db = db
        self.bus = bus
        self.iface = None
        self.my_id: str | None = None
        self.my_num: int | None = None
        self.port: str | None = None
        self.state = "starting"       # starting | no_device | connecting | connected | error
        self.error: str | None = None
        self.connected_at: float | None = None
        self.processor = PacketProcessor(db, bus, lambda: self.my_id, on_ack=self._on_ack)
        self._jobs: queue.Queue = queue.Queue()
        self._lost = threading.Event()
        self._stop = threading.Event()
        self._paused = threading.Event()   # port released on purpose (e.g. to flash firmware)
        self._last_tx = 0.0
        self._send_interval = float(cfg["radio"].get("send_interval_s", 3.0))
        self._pending_acks: dict[int, int] = {}  # packet_id -> message row id
        self._subscribed = False
        self.probe_handler: Callable[..., bool] | None = None  # set by core: LinkTester.on_routing
        self.last_rx: float | None = None          # wall time of the last packet from the radio
        self._gap_start: float | None = None       # when we last lost the radio (for coverage-gap records)
        self._gap_reason = ""
        self._sleep_gap_s = float(cfg["radio"].get("sleep_detect_s", 30))
        self._stale_s = float(cfg["radio"].get("stale_link_s", 600))

    # ---- lifecycle -------------------------------------------------------
    def start(self) -> None:
        self._subscribe()
        threading.Thread(target=self._connect_loop, name="radio-connect", daemon=True).start()
        threading.Thread(target=self._send_loop, name="radio-send", daemon=True).start()
        threading.Thread(target=self._sync_loop, name="radio-sync", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self._lost.set()
        self._close()

    def release(self, paused: bool = True) -> dict:
        """Let go of the serial port (so a flasher or the Meshtastic CLI can use it), or take it back."""
        if paused:
            self._paused.set()
            self._lost.set()          # ends the watchdog; the connect loop then closes the port and waits
        else:
            self._paused.clear()
        return self.status()

    def _subscribe(self) -> None:
        if self._subscribed:
            return
        from pubsub import pub

        pub.subscribe(self._on_receive, "meshtastic.receive")
        pub.subscribe(self._on_established, "meshtastic.connection.established")
        pub.subscribe(self._on_lost, "meshtastic.connection.lost")
        self._subscribed = True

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
        from meshtastic.serial_interface import SerialInterface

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
                self._set_state("no_device", "No Meshtastic USB device found. Plug in the Heltec V3 "
                                             "(and flash Meshtastic firmware - see docs/FLASHING.md).")
                self._stop.wait(min(backoff, 5))
                continue
            self.port = port
            self._set_state("connecting")
            self._lost.clear()
            try:
                self.iface = SerialInterface(devPath=port, timeout=60)
                self._after_connect()
                backoff = 2.0
            except BaseException as e:  # meshtastic may raise SystemExit via our_exit()
                if isinstance(e, KeyboardInterrupt):
                    raise
                self._close()
                msg = str(e) or e.__class__.__name__
                if "PermissionError" in msg or "Access is denied" in msg:
                    msg = f"{port} is busy - close the Meshtastic app / web client / serial monitor using it."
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
        log.warning("coverage gap %.0f s (%s) - DMs sent to this node during it were not logged", end - start, reason)
        self.bus.publish("gap", {"id": gid, "start": start, "end": end, "reason": reason})

    def _after_connect(self) -> None:
        info = self.iface.getMyNodeInfo() or {}
        user = info.get("user") or {}
        self.my_num = info.get("num") or getattr(self.iface.myInfo, "my_node_num", None)
        self.my_id = user.get("id") or (f"!{self.my_num:08x}" if self.my_num else None)
        self.connected_at = time.time()
        if self.my_id:
            self.db.execute("UPDATE nodes SET is_self=0 WHERE node_id<>?", (self.my_id,))
            self.db.upsert_node(self.my_id, is_self=1, last_seen=time.time())
        self.last_rx = time.time()
        self._record_gap()
        n = self.sync_nodedb()
        log.info("connected to %s on %s as %s (%s nodes in radio DB)", user.get("longName"), self.port, self.my_id, n)
        self._set_state("connected")

    def sync_nodedb(self) -> int:
        if not self.iface:
            return 0
        try:
            n = self.processor.sync_nodedb(dict(self.iface.nodes or {}), self.my_id)
            self.bus.publish("nodes_synced", {"count": n})
            return n
        except Exception:
            log.exception("node DB sync failed")
            return 0

    def _sync_loop(self) -> None:
        interval = float(self.cfg["radio"].get("nodedb_sync_s", 60))
        while not self._stop.wait(interval):
            if self.state == "connected":
                self.sync_nodedb()

    # ---- pubsub callbacks (meshtastic publishing thread) -----------------
    def _on_receive(self, packet: dict, interface: Any = None) -> None:
        if interface is not None and interface is not self.iface:
            return
        self.last_rx = time.time()
        self.processor.handle(packet)

    def _on_established(self, interface: Any = None) -> None:
        pass  # handled synchronously in _after_connect

    def _on_lost(self, interface: Any = None) -> None:
        if interface is None or interface is self.iface:
            self._lost.set()

    # ---- ACK tracking ----------------------------------------------------
    def _on_ack(self, request_id: int, from_id: str | None, error: str | None, meta: dict | None = None) -> None:
        if self.probe_handler and self.probe_handler(request_id, from_id, error, meta):
            return  # answer to a ping/traceroute (health.LinkTester)
        msg_id = self._pending_acks.get(request_id)
        msg = self.db.get_message(msg_id) if msg_id else self.db.find_out_message_by_packet(request_id)
        if not msg:
            return
        if error:
            status = f"failed:{error}"
        elif msg["to_id"] not in (None, "^all") and from_id == msg["to_id"]:
            status = "acked"            # destination confirmed delivery
        elif msg["status"] == "acked":
            return
        else:
            status = "relayed"          # implicit ack: heard a neighbour rebroadcast it
        self.db.update_message(msg["id"], status=status)
        if status == "acked" or status.startswith("failed"):
            self._pending_acks.pop(request_id, None)
        self.bus.publish("message_status", {"id": msg["id"], "status": status})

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
        if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
            raise ValueError(f"message is longer than {MAX_TEXT_BYTES} bytes")
        is_dm = dest not in ("^all", None, "")
        dest = dest if is_dm else "^all"
        row = dict(packet_id=None, rx_time=time.time(), direction="out", from_id=self.my_id, to_id=dest,
                   channel=int(channel), is_dm=int(is_dm), text=text, status="queued", source=source,
                   reply_to=reply_to)
        msg_id = self.db.insert_message(**row)
        row["id"] = msg_id
        self.bus.publish("message", row)

        def job(iface):
            p = iface.sendText(text, destinationId=dest, wantAck=True, channelIndex=int(channel), replyId=reply_to)
            pid = getattr(p, "id", None)
            if pid:
                self._pending_acks[pid] = msg_id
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

    def request_position(self, dest: str) -> Future:
        from meshtastic.protobuf import mesh_pb2, portnums_pb2

        def job(iface):
            iface.sendData(mesh_pb2.Position(), destinationId=dest, portNum=portnums_pb2.PortNum.POSITION_APP,
                           wantResponse=True)

        return self.submit(job, tx=True)

    # ---- status ----------------------------------------------------------
    def status(self) -> dict:
        s: dict[str, Any] = {
            "state": self.state, "error": self.error, "port": self.port, "my_id": self.my_id,
            "connected_at": self.connected_at, "queue": self._jobs.qsize(), "last_rx": self.last_rx,
        }
        iface = self.iface
        if iface is not None and self.state == "connected":
            try:
                user = iface.getMyUser() or {}
                s["long_name"] = user.get("longName")
                s["short_name"] = user.get("shortName")
                s["hw_model"] = user.get("hwModel")
                meta = getattr(iface, "metadata", None)
                s["firmware"] = getattr(meta, "firmware_version", None) if meta else None
                lora = iface.localNode.localConfig.lora
                from meshtastic.protobuf import config_pb2

                s["region"] = config_pb2.Config.LoRaConfig.RegionCode.Name(lora.region)
                s["modem_preset"] = config_pb2.Config.LoRaConfig.ModemPreset.Name(lora.modem_preset)
                s["hop_limit"] = lora.hop_limit
                s["needs_setup"] = lora.region == 0
                s["role"] = config_pb2.Config.DeviceConfig.Role.Name(iface.localNode.localConfig.device.role)
            except Exception:
                pass
        return s
