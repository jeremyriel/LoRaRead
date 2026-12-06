"""Turns received Meshtastic packet dicts into DB rows + events. Pure Python (no radio needed) so it is testable."""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

from .db import Database
from .events import EventBus
from .geo import valid_pos

log = logging.getLogger(__name__)

BROADCAST_NUM = 0xFFFFFFFF
BROADCAST_ID = "^all"


def num_to_id(num: int | None) -> str | None:
    if num is None:
        return None
    num = int(num)
    if num == BROADCAST_NUM:
        return BROADCAST_ID
    return f"!{num:08x}"


def clean(obj: Any) -> Any:
    """Strip protobuf 'raw' objects and bytes so a decoded dict is JSON-serialisable."""
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items() if k not in ("raw", "payload")}
    if isinstance(obj, list):
        return [clean(v) for v in obj]
    if isinstance(obj, (bytes, bytearray)):
        return obj.hex()
    return obj


def hops_taken(packet: dict) -> int | None:
    hs, hl = packet.get("hopStart"), packet.get("hopLimit")
    if hs is None:
        return None
    return max(0, int(hs) - int(hl or 0))


class PacketProcessor:
    def __init__(self, db: Database, bus: EventBus, my_id: Callable[[], str | None],
                 on_dm: Callable[[dict, str | None], Any] | None = None,
                 on_ack: Callable[[int, str | None, str | None], Any] | None = None) -> None:
        self.db = db
        self.bus = bus
        self._my_id = my_id
        self.on_dm = on_dm
        self.on_ack = on_ack
        self.on_traceroute: Callable[[int, str | None, dict], Any] | None = None

    @property
    def my_id(self) -> str | None:
        return self._my_id()

    def handle(self, packet: dict) -> None:
        try:
            self._handle(packet)
        except Exception:
            log.exception("failed to process packet %s", packet.get("id"))

    # ------------------------------------------------------------------
    def _handle(self, packet: dict) -> None:
        now = time.time()
        rx_time = float(packet.get("rxTime") or now)
        if rx_time < 1e9 or rx_time > now + 3600:  # radio clock not set
            rx_time = now
        from_id = packet.get("fromId") or num_to_id(packet.get("from"))
        to_id = packet.get("toId") or num_to_id(packet.get("to"))
        my_id = self.my_id
        decoded = packet.get("decoded")
        portnum = decoded.get("portnum", "UNKNOWN_APP") if decoded else "ENCRYPTED"
        snr = packet.get("rxSnr")
        rssi = packet.get("rxRssi")
        hops = hops_taken(packet)
        via_mqtt = bool(packet.get("viaMqtt"))
        channel = int(packet.get("channel") or 0)
        is_self = from_id == my_id and my_id is not None
        relay = packet.get("relayNode")
        relay = int(relay) & 0xFF if relay else None  # firmware only keeps the relay's last byte; 0 = not set

        self.db.log_packet(rx_time=rx_time, from_id=from_id, to_id=to_id, portnum=str(portnum),
                           channel=channel, snr=snr, rssi=rssi, hops=hops, via_mqtt=int(via_mqtt),
                           relay_node=relay)

        if from_id and not is_self:
            self.db.upsert_node(
                from_id, num=packet.get("from"), last_seen=rx_time, last_snr=snr, last_rssi=rssi,
                hops_away=hops, via_mqtt=int(via_mqtt),
            )
            if hops == 0 and not via_mqtt and my_id:
                self.db.upsert_link(from_id, my_id, "direct", snr, rx_time)
            elif hops == 1 and relay is not None and not via_mqtt:
                self._relay_link(from_id, relay, rx_time)

        if decoded:
            handler = getattr(self, f"_on_{str(portnum).lower()}", None)
            if handler:
                handler(packet, decoded, from_id, to_id, rx_time, channel, snr, rssi, hops, via_mqtt)

        self.bus.publish("packet", {
            "from_id": from_id, "to_id": to_id, "portnum": portnum, "channel": channel,
            "snr": snr, "rssi": rssi, "hops": hops, "via_mqtt": via_mqtt, "rx_time": rx_time,
            "from_name": self.db.node_name(from_id),
        })

    def _relay_link(self, from_id: str, relay: int, rx_time: float) -> None:
        """A packet that took exactly one hop was rebroadcast by a node that heard the sender directly.

        Records sender -> relay as a "relay" link (no SNR: we only see the relay's signal into this radio). Works
        for any route the mesh picks, so e.g. r1 hearing r2 shows up even when traceroutes go another way."""
        mine = {r["node_id"] for r in self.db.query("SELECT node_id FROM nodes WHERE is_mine=1 OR is_self=1")}
        relayer = self.db.node_by_last_byte(relay, among=mine)
        if relayer and relayer not in (from_id, self.my_id):
            self.db.upsert_link(from_id, relayer, "relay", None, rx_time)

    # ---- per-portnum handlers ------------------------------------------
    def _on_text_message_app(self, packet, decoded, from_id, to_id, rx_time, channel, snr, rssi, hops, via_mqtt):
        my_id = self.my_id
        if from_id == my_id and my_id is not None:
            return
        text = decoded.get("text")
        if text is None:
            payload = decoded.get("payload")
            text = payload.decode("utf-8", "replace") if isinstance(payload, (bytes, bytearray)) else ""
        is_dm = bool(my_id) and to_id == my_id
        row = dict(
            packet_id=packet.get("id"), rx_time=rx_time, direction="in", from_id=from_id, to_id=to_id,
            channel=channel, is_dm=int(is_dm), text=text, snr=snr, rssi=rssi, hops=hops,
            via_mqtt=int(via_mqtt), reply_to=decoded.get("replyId"), status="received", source="mesh",
        )
        msg_id = self.db.insert_message(**row)
        if msg_id is None:
            return  # duplicate
        row["id"] = msg_id
        row["from_name"] = self.db.node_name(from_id)
        log.info("%s %s -> %s [ch%s]: %s", "DM" if is_dm else "BC", row["from_name"], to_id, channel, text)
        self.bus.publish("message", row)
        if is_dm and self.on_dm:
            self.on_dm(row, my_id)

    def _on_position_app(self, packet, decoded, from_id, to_id, rx_time, *rest):
        pos = decoded.get("position") or {}
        lat = pos.get("latitude")
        lon = pos.get("longitude")
        if lat is None and pos.get("latitudeI") is not None:
            lat = pos["latitudeI"] * 1e-7
        if lon is None and pos.get("longitudeI") is not None:
            lon = pos["longitudeI"] * 1e-7
        if not valid_pos(lat, lon):
            return
        alt = pos.get("altitude")
        self.db.upsert_node(from_id, lat=lat, lon=lon, alt=alt, pos_time=rx_time)
        self.db.add_position(from_id, lat, lon, alt, rx_time)
        self.bus.publish("position", {"node_id": from_id, "lat": lat, "lon": lon, "alt": alt})

    def _on_nodeinfo_app(self, packet, decoded, from_id, *rest):
        user = decoded.get("user") or {}
        node_id = user.get("id") or from_id
        self.db.upsert_node(node_id, long_name=user.get("longName"), short_name=user.get("shortName"),
                            hw_model=user.get("hwModel"), role=user.get("role"))
        self.bus.publish("node", self.db.get_node(node_id))

    def _on_telemetry_app(self, packet, decoded, from_id, to_id, rx_time, *rest):
        tel = clean(decoded.get("telemetry") or {})
        fields: dict[str, Any] = {}
        for kind in ("deviceMetrics", "environmentMetrics", "powerMetrics", "airQualityMetrics",
                     "localStats", "healthMetrics", "hostMetrics"):
            data = tel.get(kind)
            if not data:
                continue
            self.db.add_telemetry(from_id, kind, data, rx_time)
            if kind == "deviceMetrics":
                fields.update(battery=data.get("batteryLevel"), voltage=data.get("voltage"),
                              ch_util=data.get("channelUtilization"), air_util_tx=data.get("airUtilTx"),
                              uptime=data.get("uptimeSeconds"))
            elif kind == "environmentMetrics":
                fields.update(temperature=data.get("temperature"), humidity=data.get("relativeHumidity"),
                              pressure=data.get("barometricPressure"))
        if fields:
            self.db.upsert_node(from_id, **fields)
        self.bus.publish("telemetry", {"node_id": from_id, "telemetry": tel})

    def _on_neighborinfo_app(self, packet, decoded, from_id, to_id, rx_time, *rest):
        ni = decoded.get("neighborinfo") or {}
        src = num_to_id(ni.get("nodeId")) or from_id
        for n in ni.get("neighbors", []) or []:
            nid = num_to_id(n.get("nodeId"))
            if nid:
                self.db.upsert_node(nid)
                self.db.upsert_link(nid, src, "neighborinfo", n.get("snr"), rx_time)
        self.bus.publish("links", {"source": "neighborinfo", "node_id": src})

    def _on_traceroute_app(self, packet, decoded, from_id, to_id, rx_time, *rest):
        my_id = self.my_id
        tr = decoded.get("traceroute") or {}
        if not decoded.get("requestId") or to_id != my_id:
            return  # only process responses to our own traceroutes
        mid = [num_to_id(x) for x in tr.get("route", []) or []]
        back_mid = [num_to_id(x) for x in tr.get("routeBack", []) or []]
        fwd = [my_id] + mid + [from_id]
        back = [from_id] + back_mid + [my_id] if ("routeBack" in tr or "snrBack" in tr) else []
        snr_fwd = [None if s is None or s <= -128 else s / 4 for s in tr.get("snrTowards", []) or []]
        snr_back = [None if s is None or s <= -128 else s / 4 for s in tr.get("snrBack", []) or []]
        for i in range(len(fwd) - 1):
            self.db.upsert_node(fwd[i + 1])
            self.db.upsert_link(fwd[i], fwd[i + 1], "traceroute", snr_fwd[i] if i < len(snr_fwd) else None, rx_time)
        for i in range(len(back) - 1):
            self.db.upsert_link(back[i], back[i + 1], "traceroute", snr_back[i] if i < len(snr_back) else None, rx_time)
        tid = self.db.add_traceroute(from_id, fwd, back)
        result = {"id": tid, "target": from_id, "route": fwd, "route_back": back,
                  "snr_towards": snr_fwd, "snr_back": snr_back}
        self.bus.publish("traceroute", result)
        if self.on_traceroute:
            self.on_traceroute(int(decoded["requestId"]), from_id, result)

    def _on_routing_app(self, packet, decoded, from_id, to_id, rx_time, channel, snr, rssi, hops, via_mqtt):
        req = decoded.get("requestId")
        if not req or not self.on_ack:
            return
        routing = decoded.get("routing") or {}
        err = routing.get("errorReason")
        self.on_ack(int(req), from_id, None if err in (None, "NONE") else err,
                    {"snr": snr, "rssi": rssi, "hops": hops})

    # ---- radio node DB mirroring ---------------------------------------
    def sync_nodedb(self, nodes: dict | None, my_id: str | None) -> int:
        """Mirror meshtastic interface.nodes into SQLite. Returns count."""
        count = 0
        for nid, n in (nodes or {}).items():
            user = n.get("user") or {}
            node_id = user.get("id") or nid
            if not node_id:
                continue
            pos = n.get("position") or {}
            dm = n.get("deviceMetrics") or {}
            lat, lon = pos.get("latitude"), pos.get("longitude")
            if not valid_pos(lat, lon):
                lat = lon = None
            last = n.get("lastHeard")
            self.db.upsert_node(
                node_id, num=n.get("num"), long_name=user.get("longName"), short_name=user.get("shortName"),
                hw_model=user.get("hwModel"), role=user.get("role"), is_self=int(node_id == my_id),
                last_snr=n.get("snr"), hops_away=n.get("hopsAway"),
                lat=lat, lon=lon, alt=pos.get("altitude") if lat is not None else None,
                pos_time=pos.get("time") if lat is not None else None,
                battery=dm.get("batteryLevel"), voltage=dm.get("voltage"), ch_util=dm.get("channelUtilization"),
                air_util_tx=dm.get("airUtilTx"), uptime=dm.get("uptimeSeconds"),
                last_seen=float(last) if last else None,
            )
            if lat is not None:
                self.db.add_position(node_id, lat, lon, pos.get("altitude"), pos.get("time"))
            count += 1
        return count
