"""MeshCore demo mode (`--demo --network meshcore`) and the stand-in radio the tests use.

`FakeMeshCore` imitates the `meshcore` library's client, so the real MeshCore backend runs unchanged on top of it.
Everything is made up: names, keys (de31....) and positions around the UIC campus in Chicago.
"""
from __future__ import annotations

import asyncio
import hashlib
import itertools
import logging
import random
import threading
import time
from types import SimpleNamespace
from typing import Any

from meshcore import EventType

from .backends.meshcore.processor import MeshCoreProcessor, node_id_of
from .backends.meshcore.radio import MeshCoreRadio

log = logging.getLogger(__name__)

HOME = (41.8708, -87.6505, 181)


def _key(prefix: str) -> str:
    return prefix + hashlib.sha256(prefix.encode()).hexdigest()[: 64 - len(prefix)]


SELF_KEY = _key("de31000001")
SELF_ID = node_id_of(SELF_KEY)
SELF_NAME = "UIC Base"

# key prefix, name, type (1 chat, 2 repeater, 3 room, 4 sensor), lat/lon offset, path of repeaters, group, contact?
NODES = [
    ("a1de3100a1b2", "Pilsen Rptr", 2, -0.0155, -0.0040, [], "mine", True),
    ("b2de3100c3d4", "Loop Tower Rptr", 2, 0.0105, 0.0220, [], "mine", True),
    ("c3de31001a2b", "Garfield Rptr", 2, 0.0090, -0.0650, ["a1"], "mine", True),
    ("d4de3100e5f6", "West Loop T1000", 1, 0.0120, -0.0080, [], "mine", True),
    ("e5de31003c4d", "Chinatown Chat", 1, -0.0180, 0.0180, [], "friend", True),
    ("f6de31005e6f", "Mesh Cafe Room", 3, -0.0030, 0.0080, [], "mine", True),
    ("17de31007011", "Lakefront Bike", 1, -0.0200, 0.0500, ["b2"], "", True),
    ("28de31007012", "Bridgeport Chat", 1, -0.0330, 0.0010, ["a1"], "", True),
    ("39de31007018", "McKinley Sensor", 4, -0.0400, -0.0250, ["a1"], "", True),
    ("4ade31007019", "Streeterville Rptr", 2, 0.0250, 0.0300, ["b2"], "", True),
    ("5bde3100701a", "New Neighbor", 1, -0.0500, 0.0350, [], "", False),
    ("6cde3100701b", "Douglas Park", 1, -0.0110, -0.0500, ["a1"], "", False),
]
KEYS = {p: _key(p) for p, *_ in NODES}
BY_PREFIX = {n[0]: n for n in NODES}
# heard only by a scan, never by advert: a repeater on the next block (answers a discover request) and two further
# out that only show up in other repeaters' neighbour lists
HIDDEN = {
    "8ede3100701d": ("Halsted Rptr", 2),
    "9fde3100701e": ("Bronzeville Rptr", 2),
    "a0de3100701f": ("Hyde Park Rptr", 2),
}
KEYS.update({p: _key(p) for p in HIDDEN})
NEIGHBOURS = {"a1": ["c3", "28", "d4", "8e"], "b2": ["4a", "e5", "17"], "c3": ["a1"], "4a": ["b2", "9f"],
              "8e": ["a1", "9f"], "9f": ["4a", "8e", "a0"], "a0": ["9f"]}
# repeater hash -> SNR of the hop into it from the base side, and back
HOP_SNR = {"a1": (7.5, 6.0), "b2": (3.0, 4.5), "c3": (-6.5, -10.25), "4a": (-3.0, -4.0)}


def contact_record(prefix: str) -> dict:
    p, name, kind, dla, dlo, path, _group, _known = BY_PREFIX[prefix]
    return {"public_key": KEYS[p], "type": kind, "flags": 0, "out_path_len": len(path), "out_path_hash_mode": 0,
            "out_path": "".join(path), "adv_name": name, "adv_name_raw": name.encode().hex().ljust(64, "0"),
            "last_advert": int(time.time()) - random.randint(60, 3000), "adv_lat": HOME[0] + dla,
            "adv_lon": HOME[1] + dlo, "lastmod": int(time.time())}


DEMO_ADMIN_PASSWORD = "attic"       # every simulated repeater's admin password (shown in the demo's help text)


def _event(kind, payload):
    return SimpleNamespace(type=kind, payload=payload)


OK = _event(EventType.OK, {})


class FakeCommands:
    def __init__(self, mc: "FakeMeshCore") -> None:
        self.mc = mc

    async def send_device_query(self):
        return _event(EventType.DEVICE_INFO, {"fw ver": 11, "ver": "v1.19.0 (demo)", "model": "Heltec V3",
                                              "max_contacts": 100, "max_channels": 8})

    async def send_appstart(self):
        return _event(EventType.SELF_INFO, self.mc.self_info)

    async def set_time(self, val):
        return OK

    async def set_manual_add_contacts(self, value):
        self.mc.self_info["manual_add_contacts"] = bool(value)
        return OK

    async def get_contacts(self):
        return _event(EventType.CONTACTS, {c["public_key"]: c for c in self.mc.contacts.values()})

    async def get_bat(self):
        return _event(EventType.BATTERY, {"level": 4120})

    async def get_channel(self, i):
        if i >= 8:
            return _event(EventType.ERROR, {})
        name, secret = self.mc.channels.get(i, ("", bytes(16)))
        return _event(EventType.CHANNEL_INFO, {"channel_idx": i, "channel_name": name, "channel_secret": secret})

    async def set_channel(self, i, name, secret):
        self.mc.channels[i] = (name, secret or bytes(16))
        return OK

    def _set(self, **kw):
        self.mc.self_info.update(kw)
        return OK

    async def set_name(self, name):
        return self._set(name=name)

    async def set_coords(self, lat, lon):
        return self._set(adv_lat=lat, adv_lon=lon)

    async def set_advert_loc_policy(self, p):
        return self._set(adv_loc_policy=p)

    async def set_radio(self, freq, bw, sf, cr):
        return self._set(radio_freq=freq, radio_bw=bw, radio_sf=sf, radio_cr=cr)

    async def set_tx_power(self, v):
        return self._set(tx_power=v)

    async def set_telemetry_mode_base(self, v):
        return self._set(telemetry_mode_base=v)

    async def set_telemetry_mode_loc(self, v):
        return self._set(telemetry_mode_loc=v)

    async def set_telemetry_mode_env(self, v):
        return self._set(telemetry_mode_env=v)

    async def send_advert(self, flood=False):
        return OK

    async def reboot(self):
        return OK

    async def add_contact(self, c):
        self.mc.contacts[c["public_key"]] = c
        return OK

    async def remove_contact(self, key):
        self.mc.contacts.pop(key, None)
        return OK

    async def send_msg(self, contact, text):
        code = next(self.mc.ids).to_bytes(4, "little")
        self.mc.sent.append((contact["public_key"], text))
        if self.mc.reachable(contact):
            self.mc.later(self.mc.delay, EventType.ACK, {"code": code.hex()})
        return _event(EventType.MSG_SENT, {"expected_ack": code, "suggested_timeout": 8000})

    async def send_chan_msg(self, channel, text):
        self.mc.sent.append((channel, text))
        return OK

    # ---- requests to other nodes
    async def send_login_sync(self, contact, password, min_timeout=0):
        await asyncio.sleep(self.mc.delay)
        if not self.mc.reachable(contact):
            return None
        console = self.mc.console(contact)
        if password not in (console.state["password"], console.state["guest.password"]):
            return None                          # a wrong password gets no answer, as on the air
        admin = password == console.state["password"]
        return _event(EventType.LOGIN_SUCCESS, {"permissions": int(admin), "is_admin": admin,
                                                "pubkey_prefix": contact["public_key"][:12]})

    async def send_cmd(self, contact, text):
        """A console command to a repeater: answered with a CLI message, like the real one."""
        if self.mc.reachable(contact):
            console = self.mc.console(contact)
            console.reset_input_buffer()
            console.write(text.encode() + b"\r")
            raw = console.out.decode()
            reply = raw.split("  -> ", 1)[1].strip() if "  -> " in raw else ""
            if reply:
                self.mc.later(self.mc.delay, EventType.CONTACT_MSG_RECV, {
                    "pubkey_prefix": contact["public_key"][:12], "txt_type": 1, "text": reply,
                    "sender_timestamp": int(time.time()), "path_len": contact.get("out_path_len", 0)})
        return _event(EventType.MSG_SENT, {"expected_ack": bytes(4), "suggested_timeout": 4000})

    async def req_status_sync(self, contact, min_timeout=0):
        await asyncio.sleep(self.mc.delay)
        if not self.mc.reachable(contact):
            return None
        self.mc.heard_direct(contact)
        return {"bat": 4050, "uptime": 345600, "noise_floor": -112, "tx_queue_len": 0, "nb_recv": 18234,
                "nb_sent": 6120, "airtime": 2210, "last_snr": 6.0, "last_rssi": -88}

    async def fetch_all_neighbours(self, contact, order_by=0, pubkey_prefix_length=4, min_timeout=0):
        if not self.mc.reachable(contact):
            return None
        me = contact["public_key"][:2]
        others = NEIGHBOURS.get(me, [])
        items = [{"pubkey": next(k for p, k in KEYS.items() if p.startswith(o))[: 2 * pubkey_prefix_length],
                  "snr": HOP_SNR.get(o, (2.0, 2.0))[0], "secs_ago": random.randint(30, 900)} for o in others]
        return {"neighbours_count": len(items), "neighbours": items}

    async def send_node_discover_req(self, filter, prefix_only=True, tag=None, since=None):
        """Zero-hop: the repeaters and sensors in direct range answer, a moment apart."""
        self.mc.sent.append(("discover", filter, tag))
        direct = [(p, kind) for p, _n, kind, _a, _o, path, *_ in NODES if not path] + [("8ede3100701d", 2)]
        for i, (p, kind) in enumerate(direct):
            if filter & (1 << kind) and KEYS[p] not in self.mc.down:
                key = KEYS[p] if not prefix_only else KEYS[p][:16]
                self.mc.later(self.mc.delay * (0.5 + i * 0.4), EventType.DISCOVER_RESPONSE, {
                    "SNR": HOP_SNR.get(p[:2], (5.25, 4.0))[1], "RSSI": -92 + 3 * i, "path_len": 0, "node_type": kind,
                    "SNR_in": HOP_SNR.get(p[:2], (5.25, 4.0))[0], "tag": tag.to_bytes(4, "little").hex(),
                    "pubkey": key})
        return _event(EventType.OK, {"tag": tag})

    async def req_telemetry_sync(self, contact, min_timeout=0):
        await asyncio.sleep(self.mc.delay)
        if not self.mc.reachable(contact) or not self.mc.permits_telemetry(contact):
            return None
        self.mc.heard_direct(contact)
        return [{"channel": 1, "type": "voltage", "value": 3.98}, {"channel": 1, "type": "temperature", "value": 4.5}]

    async def send_path_discovery_sync(self, contact, min_timeout=0):
        await asyncio.sleep(self.mc.delay)
        if not self.mc.reachable(contact):
            return None
        return _event(EventType.PATH_RESPONSE, {"pubkey_pre": contact["public_key"][:12],
                                                "out_path_len": contact["out_path_len"], "out_path_hash_len": 1,
                                                "out_path": contact["out_path"]})

    async def send_trace(self, tag, path):
        hops = path.split(",")
        half = len(hops) // 2
        out = [HOP_SNR.get(h[:2], (0.0, 0.0))[0] for h in hops[: half + 1]]
        back = [HOP_SNR.get(h[:2], (0.0, 0.0))[1] for h in reversed(hops[: half + 1])]
        jitter = lambda v: round((v + random.uniform(-1, 1)) * 4) / 4  # noqa: E731
        entries = [{"hash": h, "snr": jitter(s)} for h, s in zip(hops, out + back)]
        entries.append({"snr": jitter(back[-1])})
        if all(self.mc.reachable_hash(h) for h in hops):
            self.mc.later(self.mc.delay, EventType.TRACE_DATA, {"tag": tag, "path": entries})
        return _event(EventType.MSG_SENT, {"expected_ack": tag.to_bytes(4, "little"), "suggested_timeout": 4000})


class FakeMeshCore:
    """Just enough of meshcore.MeshCore. `delay` is how long the mesh takes to answer; `down` = unreachable keys."""

    def __init__(self, delay: float = 1.5) -> None:
        self.delay = delay
        self.down: set[str] = set()
        self.no_telemetry: set[str] = {KEYS["e5de31003c4d"]}
        self.self_info = {"adv_type": 1, "public_key": SELF_KEY, "name": SELF_NAME, "adv_lat": HOME[0],
                          "adv_lon": HOME[1], "tx_power": 22, "max_tx_power": 22, "radio_freq": 910.525,
                          "radio_bw": 62.5, "radio_sf": 7, "radio_cr": 5, "manual_add_contacts": False,
                          "adv_loc_policy": 1, "telemetry_mode_base": 1, "telemetry_mode_loc": 0,
                          "telemetry_mode_env": 0}
        self.contacts = {KEYS[n[0]]: contact_record(n[0]) for n in NODES if n[7]}
        self.channels = {0: ("Public", bytes(range(16))), 1: ("#chicago", bytes(16))}
        self.commands = FakeCommands(self)
        self.sent: list[tuple] = []
        self.ids = itertools.count(random.randint(1000, 1 << 30))
        self.subscribers: list[tuple] = []
        self.waiters: list[tuple] = []
        self.on_direct = lambda contact: None
        self.consoles: dict[str, Any] = {}       # repeater key -> its pretend console

    def console(self, contact: dict):
        from .backends.meshcore.repeater import FakeRepeaterSerial

        key = contact["public_key"]
        if key not in self.consoles:
            con = FakeRepeaterSerial()
            con.state.update(name=contact.get("adv_name") or "Repeater", password=DEMO_ADMIN_PASSWORD,
                             lat=f"{contact.get('adv_lat') or 0:.6f}", lon=f"{contact.get('adv_lon') or 0:.6f}",
                             radio="910.525,62.500,7,5")
            self.consoles[key] = con
        return self.consoles[key]

    # ---- the mesh
    def reachable(self, contact: dict) -> bool:
        return contact["public_key"] not in self.down

    def reachable_hash(self, h: str) -> bool:
        return not any(k.startswith(h) for k in self.down)

    def permits_telemetry(self, contact: dict) -> bool:
        return contact["public_key"] not in self.no_telemetry

    def heard_direct(self, contact: dict) -> None:
        if not contact.get("out_path_len"):
            self.on_direct(contact)

    # ---- the library's event interface
    def subscribe(self, kind, callback, attribute_filters=None):
        entry = (kind, callback, attribute_filters or {})
        self.subscribers.append(entry)
        return SimpleNamespace(unsubscribe=lambda: entry in self.subscribers and self.subscribers.remove(entry))

    async def emit(self, kind, payload: dict) -> None:
        for waiting in list(self.waiters):
            k, filters, fut = waiting
            if k == kind and all(payload.get(a) == v for a, v in (filters or {}).items()) and not fut.done():
                fut.set_result(_event(kind, payload))
                self.waiters.remove(waiting)
        for k, callback, filters in list(self.subscribers):
            if k == kind and all(payload.get(a) == v for a, v in filters.items()):
                await callback(_event(kind, payload))

    def later(self, delay: float, kind, payload: dict) -> None:
        loop = asyncio.get_running_loop()
        loop.call_later(delay, lambda: loop.create_task(self.emit(kind, payload)))

    async def wait_for_event(self, kind, attribute_filters=None, timeout=None):
        fut = asyncio.get_running_loop().create_future()
        self.waiters.append((kind, attribute_filters, fut))
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            return None

    async def start_auto_message_fetching(self):
        return None

    async def disconnect(self):
        return None


CHATTER = [
    "Anyone near Union Park? Testing a new antenna", "Loop repeater sounding strong from Pilsen",
    "Rain moving in off the lake, stay dry everyone", "Good morning from Chinatown!",
    "Solar repeater holding up today", "Who runs the Streeterville repeater? Great coverage",
]


class DemoMeshCoreRadio(MeshCoreRadio):
    """A MeshCoreRadio that never opens a serial port: it is "connected" to the simulated mesh."""

    demo_ports = [{"device": "DEMO", "description": "Simulated Heltec V3 (CP210x USB to UART Bridge)", "vid": 0x10C4,
                   "pid": 0xEA60, "likely_meshtastic": True, "chip": "Silicon Labs CP210x"}]
    chatter = True

    def __init__(self, cfg, db, bus, delay: float = 1.5) -> None:
        super().__init__(cfg, db, bus)
        self.fake = FakeMeshCore(delay)
        self.fake.on_direct = lambda c: setattr(self.processor, "last_direct",
                                                (time.time(), round(random.uniform(3, 8), 2), random.randint(-95, -82)))

    async def _create_client(self, port: str):
        return self.fake

    def start(self) -> None:
        self.port = "DEMO"
        self._open("DEMO")
        self._after_connect()
        self._start_thread(self._send_loop, "radio-send")
        self._start_thread(self._sync_loop, "radio-sync")
        if self.chatter:
            self._start_thread(self._chatter_loop, "demo-chatter")

    def release(self, paused: bool = True) -> dict:
        if paused:
            self.iface = None
            self._set_state("paused", "Serial port released (demo: nothing to flash). Press Reconnect when done.")
        else:
            self._open("DEMO")
            self._set_state("connected")
        return self.status()

    def emit(self, kind, payload: dict) -> None:
        """Deliver an event from the mesh, as the library would (on the radio's loop)."""
        self._run(self.fake.emit(kind, payload))

    def _chatter_loop(self) -> None:
        rnd = random.Random()
        while not self._stop.wait(rnd.uniform(20, 45)):
            if self.iface is None:
                continue
            p, name, kind, dla, dlo, path, _g, _k = rnd.choice(NODES)
            if rnd.random() < 0.15 and kind == 1:
                self.emit(EventType.CHANNEL_MSG_RECV, {"channel_idx": 0, "text": f"{name}: {rnd.choice(CHATTER)}",
                                                       "sender_timestamp": int(time.time()), "path_len": len(path),
                                                       "SNR": round(rnd.uniform(-8, 8), 2)})
            else:
                self.emit(EventType.RX_LOG_DATA, {
                    "snr": round(rnd.uniform(-8, 9), 2), "rssi": rnd.randint(-118, -80), "path_len": len(path),
                    "path": "".join(path), "path_hash_size": 1, "payload_type": 4, "payload_typename": "ADVERT",
                    "adv_key": KEYS[p], "adv_name": name, "adv_type": kind, "adv_lat": HOME[0] + dla,
                    "adv_lon": HOME[1] + dlo})


# ---------------------------------------------------------------- history
def seed(core) -> None:
    """Fill the (fresh) MeshCore demo database with simulated history."""
    db, settings, rnd = core.db, core.settings, random.Random(7)
    if db.one("SELECT COUNT(*) n FROM probes")["n"]:
        return
    settings.set("home_lat", HOME[0])
    settings.set("home_lon", HOME[1])
    settings.set("home_alt", HOME[2])
    now = time.time()
    proc = MeshCoreProcessor(db, core.bus, lambda: SELF_ID, lambda: SELF_KEY)   # no on_dm: history never replies

    def ident(prefix: str) -> str:
        return node_id_of(KEYS[prefix])

    for p, name, kind, dla, dlo, path, group, known in NODES:
        proc.contact(contact_record(p), "approved" if known else "pending")
        nid = ident(p)
        db.upsert_node(nid, last_snr=round(rnd.uniform(-8, 9), 2), last_rssi=rnd.randint(-115, -82))
        if group == "mine":
            db.set_node_flags(nid, is_mine=True, priority=2 if kind == 2 else 1)
        elif group == "friend":
            db.set_node_flags(nid, is_friend=True)
        if kind == 2 and group == "mine":
            db.set_secret(nid, DEMO_ADMIN_PASSWORD)   # my repeaters: admin login, so remote admin works
        elif kind in (2, 3):
            db.set_secret(nid, "")          # guest login without a password
        for k in range(24):
            db.add_telemetry(nid, "deviceMetrics", {"voltage": round(3.85 + 0.25 * rnd.random(), 2)},
                             now - 3600 * (24 - k))
        if not path:
            db.upsert_link(nid, SELF_ID, "direct", round(rnd.uniform(-2, 8), 2), now - rnd.randint(60, 3000))

    def backdate(t: float) -> None:
        db.execute("UPDATE messages SET rx_time=? WHERE id=(SELECT MAX(id) FROM messages)", (t,))

    def dm(prefix: str, t: float, text: str, reply: str | None = None, signature: str | None = None) -> None:
        nid = ident(prefix)
        proc.contact_message({"pubkey_prefix": nid, "text": text, "sender_timestamp": int(t),
                              "txt_type": 2 if signature else 0, "signature": signature, "path_len": 0,
                              "SNR": round(rnd.uniform(-4, 8), 2)})
        backdate(t)
        if reply:
            db.execute("UPDATE messages SET reply_status='replied' WHERE id=(SELECT MAX(id) FROM messages)")
            db.insert_message(packet_id=None, rx_time=t + 4, direction="out", from_id=SELF_ID, to_id=nid, channel=0,
                              is_dm=1, text=reply, status="acked", source="auto")

    for j, (p, text) in enumerate([("4ade31007019", "Streeterville repeater is back up"),
                                   ("e5de31003c4d", "Good morning from Chinatown!"),
                                   ("17de31007011", "Rolling down the lakefront trail"),
                                   ("28de31007012", "Bridgeport hears the Pilsen repeater fine")]):
        t = now - 9 * 3600 + j * 5400
        proc.channel_message({"channel_idx": 0, "text": f"{BY_PREFIX[p][1]}: {text}", "sender_timestamp": int(t),
                              "path_len": len(BY_PREFIX[p][5]), "SNR": 4.0})
        backdate(t)
    dm("17de31007011", now - 4 * 3600, "can you hear me from the lake?", "Got your message over LoRa!")
    dm("d4de3100e5f6", now - 2 * 3600, "testing from the West Loop", "Message received!")
    for j, (who, text) in enumerate([("e5de31003c4d", "Coffee meetup Saturday at 10?"),
                                     ("28de31007012", "Count me in")]):
        dm("f6de31005e6f", now - 3 * 3600 + j * 700, text, signature=KEYS[who][:8])

    for p, *_ in NODES:
        nid = ident(p)
        _p, _n, kind, _a, _o, path, group, _known = BY_PREFIX[p]
        if not group:
            continue
        for h in (26, 20, 14, 8, 2):
            t = now - h * 3600 + rnd.randint(0, 600)
            ok = not (p.startswith("c3") and h == 8)
            trace = kind == 2 and bool(path) and ok
            row = {"time": t, "node_id": nid, "kind": "traceroute" if kind == 2 and path else "ping",
                   "trigger": "scheduled", "status": "ok" if ok else "timeout", "done_time": t + 3,
                   "error": None if ok else "the trace did not come back", "hops": len(path)}
            if ok and not trace:
                row.update(rtt_s=round(rnd.uniform(1, 3), 2), snr=round(rnd.uniform(0, 8), 2),
                           rssi=rnd.randint(-100, -84))
            if trace:
                snrs = [HOP_SNR[path[0]][0], HOP_SNR[p[:2]][0], HOP_SNR[p[:2]][1], HOP_SNR[path[0]][1]]
                result = proc.trace(0, nid, path, snrs)
                weakest = min(snrs)
                i = snrs.index(weakest)
                hops = list(zip(result["route"], result["route"][1:])) + list(
                    zip(result["route_back"], result["route_back"][1:]))
                import json

                row.update(snr=weakest, weak_from=hops[i][0], weak_to=hops[i][1],
                           route=json.dumps({k: result[k] for k in ("route", "route_back", "snr_towards", "snr_back")}))
            db.execute(f"INSERT INTO probes({','.join(row)}) VALUES({','.join('?' * len(row))})", list(row.values()))
    proc.neighbours(ident("a1de3100a1b2"), [{"pubkey": KEYS["c3de31001a2b"][:12], "snr": -6.5, "secs_ago": 120}])
    db.add_gap(now - 7.5 * 3600, now - 7.4 * 3600, "host PC was asleep / suspended")
