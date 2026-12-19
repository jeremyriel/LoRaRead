"""Turns MeshCore events (as plain dicts) into DB rows + bus events. No radio or library needed, so it is testable.

Identity: every node has a 32-byte public key. We use its first 6 bytes (12 hex characters) as node_id, which is
exactly what the radio reports as the sender of a direct message.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any, Callable

from ...db import Database
from ...events import EventBus
from ...geo import valid_pos

log = logging.getLogger(__name__)

ID_LEN = 12
KINDS = {1: "companion", 2: "repeater", 3: "room", 4: "sensor"}
SERVER_KINDS = ("repeater", "room", "sensor")     # never auto-replied to
TXT_PLAIN, TXT_CLI, TXT_SIGNED = 0, 1, 2           # message text types (signed = a room server relaying a post)
PAYLOAD_TXT = 2
DIRECT_PATH = 255                                   # path_len of a message that was routed, not flooded


def node_id_of(public_key: str) -> str:
    return public_key[:ID_LEN].lower()


def message_key(timestamp: int, text: str, salt: str = "") -> int:
    """MeshCore messages carry no packet id: derive one so a re-sent copy is not logged twice."""
    d = hashlib.sha256(f"{salt}|{timestamp}|{text}".encode("utf-8")).digest()
    return int.from_bytes(d[:4], "little") & 0x7FFFFFFF


def split_sender(text: str) -> tuple[str | None, str]:
    """Channel messages are "Name: text"; the radio gives no sender id."""
    name, sep, body = text.partition(": ")
    return (name, body) if sep and 0 < len(name) <= 32 else (None, text)


class MeshCoreProcessor:
    def __init__(self, db: Database, bus: EventBus, my_id: Callable[[], str | None],
                 my_key: Callable[[], str | None] = lambda: None) -> None:
        self.db = db
        self.bus = bus
        self._my_id = my_id
        self._my_key = my_key
        self.on_dm: Callable[[dict, str | None], Any] | None = None
        self.on_traceroute: Callable[[int, str | None, dict], Any] | None = None
        self.last_direct: tuple[float, float | None, int | None] | None = None   # (when, snr, rssi) heard 0-hop
        self._unreadable_at = 0.0

    @property
    def my_id(self) -> str | None:
        return self._my_id()

    # ---- lookups ----------------------------------------------------------
    def resolve_prefix(self, prefix: str) -> str | None:
        """A path hash (leading bytes of a public key) -> node_id, only when unambiguous. My own nodes win."""
        rows = self.db.query("SELECT node_id, is_mine, is_self FROM nodes WHERE pubkey LIKE ? OR node_id LIKE ?",
                             (prefix.lower() + "%", prefix.lower() + "%"))
        mine = [r["node_id"] for r in rows if r["is_mine"] or r["is_self"]]
        if len(mine) == 1:
            return mine[0]
        return rows[0]["node_id"] if len(rows) == 1 else None

    # ---- contacts and adverts ---------------------------------------------
    def contact(self, c: dict, state: str | None) -> str | None:
        """A contact record from the radio. state: "approved" (on the radio), "pending" (heard, not added)."""
        key = (c.get("public_key") or "").lower()
        if len(key) < ID_LEN:
            return None
        node_id = node_id_of(key)
        if node_id == self.my_id:
            return node_id
        name = (c.get("adv_name") or "").strip() or None
        lat, lon = c.get("adv_lat"), c.get("adv_lon")
        if not valid_pos(lat, lon):
            lat = lon = None
        now = time.time()
        heard = c.get("last_advert") or 0
        heard = float(heard) if 1.6e9 < heard <= now + 300 else None   # a sender with an unset clock reports junk
        hops = c.get("out_path_len")
        known = self.db.get_node(node_id)
        self.db.upsert_node(
            node_id, pubkey=key, long_name=name, short_name=name[:16] if name else None,
            kind=KINDS.get(c.get("type"), "companion"), role=KINDS.get(c.get("type"), "companion").upper(),
            contact_state=state, contact_json=json.dumps(c, default=str),
            hops_away=hops if isinstance(hops, int) and hops >= 0 else None,
            lat=lat, lon=lon, pos_time=heard if lat is not None else None,
            last_seen=heard if heard else (None if known else now),
        )
        if lat is not None:
            self.db.add_position(node_id, lat, lon, None, heard or now)
        return node_id

    def new_contact(self, c: dict) -> None:
        """An advert from a node the radio does not have: wait for the user to approve it."""
        key = (c.get("public_key") or "").lower()
        node = self.db.get_node(node_id_of(key)) if key else None
        state = "approved" if node and node.get("contact_state") == "approved" else "pending"
        node_id = self.contact(c, state)
        if node_id:
            self.db.upsert_node(node_id, last_seen=time.time())
            self.bus.publish("node", self.db.get_node(node_id))

    def advertisement(self, payload: dict) -> None:
        key = (payload.get("public_key") or "").lower()
        if len(key) >= ID_LEN:
            node_id = node_id_of(key)
            self.db.upsert_node(node_id, pubkey=key if len(key) == 64 else None, last_seen=time.time())
            self.bus.publish("node", self.db.get_node(node_id))

    # ---- messages ----------------------------------------------------------
    def contact_message(self, m: dict) -> None:
        prefix = (m.get("pubkey_prefix") or "").lower()
        txt_type = m.get("txt_type", TXT_PLAIN)
        if not prefix or txt_type == TXT_CLI:    # repeater console replies are not conversation
            return
        now = time.time()
        text = (m.get("text") or "").rstrip("\x00")
        sent = int(m.get("sender_timestamp") or 0)
        node = self.db.get_node(prefix) or {}
        path_len = m.get("path_len")
        hops = None if path_len is None or path_len == DIRECT_PATH else int(path_len)
        author = None
        if txt_type == TXT_SIGNED:
            sig = (m.get("signature") or "").lower()
            who = self.db.one("SELECT long_name FROM nodes WHERE pubkey LIKE ?", (sig + "%",)) if sig else None
            author = (who or {}).get("long_name") or (sig and f"[{sig}]") or "someone"
        self.db.upsert_node(prefix, last_seen=now, last_snr=m.get("SNR"), hops_away=hops)
        row = dict(
            packet_id=message_key(sent, text, m.get("signature") or ""), rx_time=now, direction="in",
            from_id=prefix, to_id=self.my_id, channel=0, is_dm=1, text=text, snr=m.get("SNR"), hops=hops,
            status="received", source="mesh", sender_name=author,
        )
        msg_id = self.db.insert_message(**row)
        if msg_id is None:
            return
        row["id"] = msg_id
        row["from_name"] = author or self.db.node_name(prefix)
        log.info("DM %s: %s", row["from_name"], text)
        self.bus.publish("message", row)
        # only a person's chat node gets an automatic reply - never a room, repeater or sensor
        server = node.get("kind") in SERVER_KINDS or txt_type == TXT_SIGNED
        if self.on_dm and not server:
            self.on_dm(row, self.my_id)

    def channel_message(self, m: dict) -> None:
        now = time.time()
        sender, text = split_sender((m.get("text") or "").rstrip("\x00"))
        sent = int(m.get("sender_timestamp") or 0)
        channel = int(m.get("channel_idx") or 0)
        pid = message_key(sent, text, f"{channel}|{sender}")
        if self.db.one("SELECT 1 FROM messages WHERE direction='in' AND from_id IS NULL AND packet_id=?", (pid,)):
            return
        path_len = m.get("path_len")
        row = dict(
            packet_id=pid, rx_time=now, direction="in", from_id=None, to_id="^all", channel=channel, is_dm=0,
            text=text, snr=m.get("SNR"), rssi=m.get("RSSI"),
            hops=None if path_len is None or path_len == DIRECT_PATH else int(path_len),
            status="received", source="mesh", sender_name=sender,
        )
        row["id"] = self.db.insert_message(**row)
        row["from_name"] = sender or "?"
        log.info("BC %s [ch%s]: %s", row["from_name"], channel, text)
        self.bus.publish("message", row)

    # ---- the radio's log of everything it received ---------------------------
    def rx_log(self, d: dict) -> None:
        now = time.time()
        snr, rssi = d.get("snr"), d.get("rssi")
        hops = d.get("path_len")
        path = d.get("path") or ""
        size = int(d.get("path_hash_size") or 1)
        kind = str(d.get("payload_typename") or "UNKNOWN")
        adv_key = (d.get("adv_key") or "").lower()
        from_id = node_id_of(adv_key) if adv_key else None
        if from_id == self.my_id:
            return
        if hops == 0:
            self.last_direct = (now, snr, rssi)
        self.db.log_packet(rx_time=now, from_id=from_id, to_id=None, portnum=kind, channel=0, snr=snr, rssi=rssi,
                           hops=hops, via_mqtt=0, relay_node=None)
        if from_id:
            lat, lon = d.get("adv_lat"), d.get("adv_lon")
            if not valid_pos(lat, lon):
                lat = lon = None
            name = d.get("adv_name") or None
            node_kind = KINDS.get(d.get("adv_type"))
            self.db.upsert_node(
                from_id, pubkey=adv_key, long_name=name, short_name=name[:16] if name else None,
                kind=node_kind, role=node_kind.upper() if node_kind else None, last_seen=now,
                last_snr=snr if hops == 0 else None, last_rssi=rssi if hops == 0 else None, hops_away=hops,
                lat=lat, lon=lon, pos_time=now if lat is not None else None,
            )
            node = self.db.get_node(from_id)
            if not node.get("contact_state"):
                self.db.upsert_node(from_id, contact_state="pending")
            if hops == 0 and self.my_id:
                self.db.upsert_link(from_id, self.my_id, "direct", snr, now)
            elif hops == 1 and path:
                relayer = self.resolve_prefix(path[-2 * size:])
                if relayer and relayer != from_id:
                    self.db.upsert_link(from_id, relayer, "relay", None, now)
        elif d.get("payload_type") == PAYLOAD_TXT:
            self._maybe_unreadable(d.get("pkt_payload"), now)
        self.bus.publish("packet", {
            "from_id": from_id, "to_id": None, "portnum": kind, "channel": 0, "snr": snr, "rssi": rssi,
            "hops": hops, "via_mqtt": False, "rx_time": now,
            "from_name": self.db.node_name(from_id) if from_id else "(encrypted)",
        })

    def _maybe_unreadable(self, payload: Any, now: float) -> None:
        """A DM addressed to us from a node that is not a contact cannot be decrypted. Say so, once a minute."""
        key = self._my_key()
        if not isinstance(payload, (bytes, bytearray)) or len(payload) < 2 or not key or now - self._unreadable_at < 60:
            return
        if payload[0] != int(key[:2], 16):
            return
        src = f"{payload[1]:02x}"
        if self.db.one("SELECT 1 FROM nodes WHERE contact_state='approved' AND pubkey LIKE ?", (src + "%",)):
            return
        self._unreadable_at = now
        who = self.db.query("SELECT node_id FROM nodes WHERE contact_state='pending' AND pubkey LIKE ?", (src + "%",))
        name = self.db.node_name(who[0]["node_id"]) if len(who) == 1 else None
        self.bus.publish("unreadable_dm", {"node_id": who[0]["node_id"] if len(who) == 1 else None, "name": name})

    # ---- answers to our own requests ------------------------------------------
    def telemetry(self, node_id: str, lpp: list[dict] | None) -> None:
        if not lpp:
            return
        data: dict[str, Any] = {}
        for item in lpp:
            t, v = item.get("type"), item.get("value")
            if t == "voltage":
                data.setdefault("voltage", v)
            elif t == "temperature":
                data.setdefault("temperature", v)
            elif t == "humidity":
                data.setdefault("relativeHumidity", v)
            elif t == "barometer":
                data.setdefault("barometricPressure", v)
            elif t == "gps" and isinstance(v, dict) and valid_pos(v.get("latitude"), v.get("longitude")):
                self.db.upsert_node(node_id, lat=v["latitude"], lon=v["longitude"], alt=v.get("altitude"),
                                    pos_time=time.time())
        dev = {k: data[k] for k in ("voltage",) if k in data}
        env = {k: data[k] for k in ("temperature", "relativeHumidity", "barometricPressure") if k in data}
        if dev:
            self.db.add_telemetry(node_id, "deviceMetrics", dev)
            self.db.upsert_node(node_id, voltage=dev.get("voltage"))
        if env:
            self.db.add_telemetry(node_id, "environmentMetrics", env)
            self.db.upsert_node(node_id, temperature=env.get("temperature"), humidity=env.get("relativeHumidity"),
                                pressure=env.get("barometricPressure"))
        self.bus.publish("telemetry", {"node_id": node_id, "telemetry": data})

    def repeater_status(self, node_id: str, s: dict) -> None:
        volts = round(s["bat"] / 1000, 2) if s.get("bat") else None
        data = {"voltage": volts, "uptimeSeconds": s.get("uptime"), "noiseFloor": s.get("noise_floor"),
                "txQueueLen": s.get("tx_queue_len"), "packetsReceived": s.get("nb_recv"),
                "packetsSent": s.get("nb_sent"), "airtimeSeconds": s.get("airtime")}
        self.db.add_telemetry(node_id, "deviceMetrics", {k: v for k, v in data.items() if v is not None})
        self.db.upsert_node(node_id, voltage=volts, uptime=s.get("uptime"), last_seen=time.time())
        self.bus.publish("telemetry", {"node_id": node_id, "telemetry": data})

    def neighbours(self, node_id: str, items: list[dict]) -> None:
        """A repeater's neighbour list: who it hears directly, and how well."""
        now = time.time()
        for n in items or []:
            key = (n.get("pubkey") or "").lower()
            other = node_id_of(key) if len(key) >= ID_LEN else self.resolve_prefix(key)
            if other:
                self.db.upsert_node(other)
                self.db.upsert_link(other, node_id, "neighborinfo", n.get("snr"), now - max(0, n.get("secs_ago") or 0))
        self.bus.publish("links", {"source": "neighborinfo", "node_id": node_id})

    def trace(self, request_id: int, target: str, forward_hashes: list[str], snrs: list[float]) -> dict:
        """A path trace that went out to `target` and came back the same way. snrs are in path order, each measured
        by the node receiving that hop: len(forward)+1 on the way out, the same number on the way back."""
        my_id = self.my_id
        mids = [self.resolve_prefix(h) or f"?{h}" for h in forward_hashes]
        n = len(mids) + 1
        fwd = [my_id, *mids, target]
        back = [target, *reversed(mids), my_id]
        snr_fwd, snr_back = snrs[:n], snrs[n:2 * n]
        now = time.time()
        for path, values in ((fwd, snr_fwd), (back, snr_back)):
            for i in range(len(path) - 1):
                a, b = path[i], path[i + 1]
                if a.startswith("?") or b.startswith("?"):
                    continue
                self.db.upsert_link(a, b, "traceroute", values[i] if i < len(values) else None, now)
        tid = self.db.add_traceroute(target, fwd, back)
        result = {"id": tid, "target": target, "route": fwd, "route_back": back,
                  "snr_towards": snr_fwd, "snr_back": snr_back}
        self.bus.publish("traceroute", result)
        if self.on_traceroute:
            self.on_traceroute(request_id, target, result)
        return result
