"""USB serial connection to a Meshtastic radio. The shared connect / watchdog / send-queue logic is in
backends/base.py; this module adds what is Meshtastic-specific."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future
from typing import Any

from .backends.base import KNOWN_VIDS, RadioBackend, detect_port, list_serial_ports  # noqa: F401  (re-exported)
from .db import Database
from .events import EventBus
from .processor import PacketProcessor

log = logging.getLogger(__name__)


class RadioManager(RadioBackend):
    network = "meshtastic"
    max_text_bytes = 200
    capabilities = {"traceroute": True, "request_position": True, "contacts": False, "repeaters": False,
                    "rooms": False}
    no_device_message = ("No Meshtastic USB device found. Plug in the Heltec V3 "
                         "(and flash Meshtastic firmware - see docs/FLASHING.md).")

    def __init__(self, cfg: dict, db: Database, bus: EventBus) -> None:
        super().__init__(cfg, db, bus)
        self.processor = PacketProcessor(db, bus, lambda: self.my_id, on_ack=self._on_ack)
        self._pending_acks: dict[int, int] = {}  # packet_id -> message row id
        self._subscribed = False

    # ---- lifecycle -------------------------------------------------------
    def start(self) -> None:
        self._subscribe()
        super().start()
        self._start_thread(self._sync_loop, "radio-sync")

    def stop(self) -> None:
        super().stop()
        self._unsubscribe()

    def _subscribe(self) -> None:
        if self._subscribed:
            return
        from pubsub import pub

        pub.subscribe(self._on_receive, "meshtastic.receive")
        pub.subscribe(self._on_established, "meshtastic.connection.established")
        pub.subscribe(self._on_lost, "meshtastic.connection.lost")
        self._subscribed = True

    def _unsubscribe(self) -> None:
        if not self._subscribed:
            return
        from pubsub import pub

        for fn, topic in ((self._on_receive, "meshtastic.receive"),
                          (self._on_established, "meshtastic.connection.established"),
                          (self._on_lost, "meshtastic.connection.lost")):
            try:
                pub.unsubscribe(fn, topic)
            except Exception:
                pass
        self._subscribed = False

    def _open(self, port: str) -> None:
        from meshtastic.serial_interface import SerialInterface

        self.iface = SerialInterface(devPath=port, timeout=60)

    def _after_connect(self) -> None:
        info = self.iface.getMyNodeInfo() or {}
        user = info.get("user") or {}
        self.my_num = info.get("num") or getattr(self.iface.myInfo, "my_node_num", None)
        self.my_id = user.get("id") or (f"!{self.my_num:08x}" if self.my_num else None)
        self.connected_at = time.time()
        self._mark_self()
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

    # ---- sending ---------------------------------------------------------
    def _transmit(self, iface, msg_id: int, text: str, dest: str, channel: int, reply_to: int | None) -> int | None:
        p = iface.sendText(text, destinationId=dest, wantAck=True, channelIndex=channel, replyId=reply_to)
        pid = getattr(p, "id", None)
        if pid:
            self._pending_acks[pid] = msg_id
        return pid

    def request_position(self, dest: str) -> Future:
        from meshtastic.protobuf import mesh_pb2, portnums_pb2

        def job(iface):
            iface.sendData(mesh_pb2.Position(), destinationId=dest, portNum=portnums_pb2.PortNum.POSITION_APP,
                           wantResponse=True)

        return self.submit(job, tx=True)

    # ---- status ----------------------------------------------------------
    def _device_status(self, iface) -> dict:
        from meshtastic.protobuf import config_pb2

        s: dict[str, Any] = {}
        try:
            user = iface.getMyUser() or {}
            s["long_name"] = user.get("longName")
            s["short_name"] = user.get("shortName")
            s["hw_model"] = user.get("hwModel")
            meta = getattr(iface, "metadata", None)
            s["firmware"] = getattr(meta, "firmware_version", None) if meta else None
            lora = iface.localNode.localConfig.lora
            s["region"] = config_pb2.Config.LoRaConfig.RegionCode.Name(lora.region)
            s["modem_preset"] = config_pb2.Config.LoRaConfig.ModemPreset.Name(lora.modem_preset)
            s["hop_limit"] = lora.hop_limit
            s["needs_setup"] = lora.region == 0
            s["role"] = config_pb2.Config.DeviceConfig.Role.Name(iface.localNode.localConfig.device.role)
        except Exception:
            pass
        return s
