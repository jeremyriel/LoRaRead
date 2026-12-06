"""Demo mode: a simulated mesh so LoRaRead can be explored (and screenshotted) without a radio.

Run:  python -m loraread --demo      (uses data/demo.db, rebuilt on every start; your real data/loraread.db is untouched)

Everything here is made up: node names, IDs (!de30....), positions around the UIC campus in Chicago, messages,
telemetry and link checks. `DemoRadio` stands in for the USB radio. It reports itself as a connected Heltec V3 and
answers pings, traceroutes and texts from the simulated topology, so the Ping/Traceroute buttons and scheduled link
checks work live. It also sends a little background traffic so the dashboard keeps moving.
"""
from __future__ import annotations

import itertools
import json
import logging
import random
import threading
import time
from types import SimpleNamespace

from .radio import RadioManager

log = logging.getLogger(__name__)

HOME = (41.8708, -87.6505, 181)          # University of Illinois Chicago (UIC), east campus
SELF_ID, SELF_LONG, SELF_SHORT = "!de300001", "UIC Base Station", "UICB"

# id, long name, short, lat offset, lon offset, hardware, role, hops away, relay (for hops >= 1), group
NODES = [
    ("!de30a1b2", "Pilsen Roof", "PLSN", -0.0155, -0.0040, "RAK4631", "CLIENT_BASE", 0, None, "mine"),
    ("!de30c3d4", "Loop Tower Relay", "LOOP", 0.0105, 0.0220, "STATION_G2", "ROUTER", 0, None, "mine"),
    ("!de30e5f6", "West Loop Handheld", "WLHH", 0.0120, -0.0080, "T_ECHO", "CLIENT", 0, None, "mine"),
    ("!de301a2b", "Garfield Park Solar", "GRFD", 0.0090, -0.0650, "RAK4631", "CLIENT", 1, "!de30a1b2", "mine"),
    ("!de303c4d", "Chinatown Mesh", "CHTN", -0.0180, 0.0180, "HELTEC_V3", "CLIENT", 0, None, "friend"),
    ("!de305e6f", "Hyde Park Router", "HYDE", -0.0700, 0.0600, "STATION_G2", "ROUTER", 2, "!de30c3d4", "friend"),
    ("!de307011", "Lakefront Bike", "BIKE", -0.0200, 0.0500, "TRACKER_T1000_E", "TRACKER", 1, "!de30c3d4", ""),
    ("!de307012", "Navy Pier Handheld", "NAVY", 0.0210, 0.0400, "T_DECK", "CLIENT", 1, "!de30c3d4", ""),
    ("!de307013", "Bridgeport Attic", "BRPT", -0.0350, -0.0050, "HELTEC_V3", "CLIENT", 0, None, ""),
    ("!de307014", "Little Italy Cafe", "LITL", -0.0040, -0.0060, "HELTEC_MESH_NODE_T114", "CLIENT", 0, None, ""),
    ("!de307015", "Ukrainian Village", "UKVL", 0.0260, -0.0300, "RAK4631", "CLIENT", 1, "!de30e5f6", ""),
    ("!de307016", "Logan Square Base", "LGSQ", 0.0500, -0.0500, "STATION_G2", "CLIENT_BASE", 2, "!de30e5f6", ""),
    ("!de307017", "Wicker Park Rover", "WICK", 0.0350, -0.0250, "HELTEC_WIRELESS_TRACKER", "CLIENT", 1, "!de30e5f6", ""),
    ("!de307018", "McKinley Park Sensor", "MCKP", -0.0400, -0.0300, "RAK4631", "SENSOR", 2, "!de30a1b2", ""),
    ("!de307019", "Streeterville Highrise", "STVL", 0.0250, 0.0300, "STATION_G2", "ROUTER", 0, None, ""),
    ("!de30701a", "Bronzeville Node", "BRZV", -0.0450, 0.0300, "T_ECHO", "CLIENT", 1, "!de30c3d4", ""),
    ("!de30701b", "Douglas Park Walker", "DGLS", -0.0080, -0.0450, "TBEAM", "CLIENT", 1, "!de30a1b2", ""),
]
BY_ID = {n[0]: n for n in NODES}
MOBILE = {"!de307011", "!de307012", "!de307017", "!de30e5f6", "!de30701b"}
ENV = {"!de301a2b", "!de307018", "!de30c3d4"}

# link quality in both directions: (snr dB heard by the far node, snr dB heard by us, rssi dBm heard by us)
DIRECT = {
    "!de30a1b2": (6.25, 6.0, -88), "!de30c3d4": (3.5, 2.75, -101), "!de30e5f6": (-4.5, -6.25, -113),
    "!de303c4d": (5.0, 4.5, -94), "!de307013": (1.25, 0.5, -107), "!de307014": (8.5, 9.25, -79),
    "!de307019": (-1.0, -2.25, -109),
}
# traceroute paths for relayed nodes: intermediate hops and the SNR of each hop out and back
ROUTES = {
    "!de301a2b": (["!de30a1b2"], [5.5, -8.75], [-7.25, 6.0]),
    "!de305e6f": (["!de30c3d4", "!de307019"], [3.25, 4.0, -9.5], [-11.0, 3.75, 2.5]),
    "!de307011": (["!de30c3d4"], [3.0, 1.5], [0.75, 2.75]),
    "!de307012": (["!de30c3d4"], [3.5, -2.0], [-3.25, 2.5]),
    "!de307015": (["!de30e5f6"], [-4.25, 2.0], [1.5, -6.0]),
    "!de307016": (["!de30e5f6", "!de307017"], [-4.5, 3.0, -5.5], [-6.75, 2.25, -6.0]),
    "!de307017": (["!de30e5f6"], [-4.0, 4.25], [3.75, -6.5]),
    "!de307018": (["!de30a1b2", "!de307013"], [6.0, 2.5, -7.0], [-8.0, 1.75, 6.25]),
    "!de30701a": (["!de30c3d4"], [3.0, -1.25], [-2.0, 2.75]),
    "!de30701b": (["!de30a1b2"], [6.0, 0.5], [-0.75, 6.25]),
}

SYSTEM_PROMPT = None  # filled from Settings.DEFAULTS at seed time


def _num(nid: str) -> int:
    return int(nid[1:], 16)


def _pos(nid: str) -> tuple[float, float]:
    n = BY_ID[nid]
    return HOME[0] + n[3], HOME[1] + n[4]


# ---------------------------------------------------------------- simulated radio
class _FakeNode:
    """Just enough of meshtastic's Node for the Radio tab: real protobuf config objects with sensible values."""

    def __init__(self, owner: dict) -> None:
        from meshtastic.protobuf import channel_pb2, config_pb2, localonly_pb2

        self.owner = owner
        self.localConfig = localonly_pb2.LocalConfig()
        self.moduleConfig = localonly_pb2.LocalModuleConfig()
        lc, mc = self.localConfig, self.moduleConfig
        lc.lora.region = config_pb2.Config.LoRaConfig.RegionCode.Value("US")
        lc.lora.modem_preset = config_pb2.Config.LoRaConfig.ModemPreset.Value("LONG_FAST")
        lc.lora.use_preset, lc.lora.tx_enabled, lc.lora.hop_limit, lc.lora.tx_power = True, True, 3, 22
        lc.device.role = config_pb2.Config.DeviceConfig.Role.Value("CLIENT")
        lc.device.serial_enabled = True
        lc.device.node_info_broadcast_secs = 10800
        lc.position.fixed_position = True
        lc.position.position_broadcast_secs = 900
        lc.display.screen_on_secs = 60
        lc.bluetooth.enabled = True
        mc.telemetry.device_update_interval = 1800
        mc.telemetry.environment_update_interval = 1800
        mc.neighbor_info.enabled = True
        mc.neighbor_info.update_interval = 14400
        ch = channel_pb2.Channel(index=0, role=channel_pb2.Channel.Role.Value("PRIMARY"))
        ch.settings.psk = b"\x01"
        self.channels = [ch]

    def beginSettingsTransaction(self): pass
    def commitSettingsTransaction(self): pass
    def writeConfig(self, section): log.info("demo radio: wrote %s (simulated)", section)
    def reboot(self, secs=5): log.info("demo radio: reboot (simulated)")
    def setFixedPosition(self, lat, lon, alt): self.localConfig.position.fixed_position = True
    def removeFixedPosition(self): self.localConfig.position.fixed_position = False
    def setURL(self, url, addOnly=False): log.info("demo radio: channel URL set (simulated)")
    def getURL(self, includeAll=True): return "https://meshtastic.org/e/#CgMSAQESBggBQANIAQ"

    def setOwner(self, long_name=None, short_name=None, **_):
        if long_name:
            self.owner["longName"] = long_name
        if short_name:
            self.owner["shortName"] = short_name


class _FakeInterface:
    """Stands in for meshtastic.SerialInterface. Answers are delivered back through the radio's normal receive path."""

    def __init__(self, radio: "DemoRadio") -> None:
        self.radio = radio
        self.user = {"id": SELF_ID, "longName": SELF_LONG, "shortName": SELF_SHORT, "hwModel": "HELTEC_V3"}
        self.localNode = _FakeNode(self.user)
        self.metadata = SimpleNamespace(firmware_version="2.7.15.567b8ea")
        self.myInfo = SimpleNamespace(my_node_num=_num(SELF_ID))
        self.nodes: dict = {}
        self._ids = itertools.count(random.randint(0x10000000, 0x7FFFFFFF))
        self._rnd = random.Random()

    def getMyUser(self): return dict(self.user)
    def getMyNodeInfo(self): return {"num": _num(SELF_ID), "user": dict(self.user)}
    def close(self): pass

    def _later(self, delay: float, packet: dict) -> None:
        def deliver():
            packet.setdefault("rxTime", time.time())
            self.radio._on_receive(packet, interface=self)
        threading.Timer(delay, deliver).start()

    def _routing(self, request_id: int, frm: str, hops: int, error: str = "NONE") -> dict:
        snr, rssi = _link_from(frm, self._rnd)
        return {"id": next(self._ids), "from": _num(frm), "fromId": frm, "to": _num(SELF_ID), "toId": SELF_ID,
                "hopStart": 3, "hopLimit": 3 - hops, "rxSnr": snr, "rxRssi": rssi,
                "decoded": {"portnum": "ROUTING_APP", "requestId": request_id, "routing": {"errorReason": error}}}

    def sendText(self, text, destinationId="^all", wantAck=False, channelIndex=0, replyId=None, **_):
        pid = next(self._ids)
        if destinationId in BY_ID:
            n = BY_ID[destinationId]
            self._later(self._rnd.uniform(1.5, 4 + 2 * n[7]), self._routing(pid, destinationId, n[7]))
        return SimpleNamespace(id=pid)

    def sendData(self, data, destinationId="^all", portNum=None, wantAck=False, wantResponse=False, hopLimit=None, **_):
        from meshtastic.protobuf import portnums_pb2

        pid = next(self._ids)
        n = BY_ID.get(destinationId)
        if not n:
            return SimpleNamespace(id=pid)
        hops = n[7]
        if portNum == portnums_pb2.PortNum.PRIVATE_APP:            # ping
            if hops and self._rnd.random() < 0.9:                     # implicit ACK from the first relay
                self._later(0.8, {**self._routing(pid, SELF_ID, 0), "fromId": SELF_ID, "from": _num(SELF_ID)})
            if self._rnd.random() < 0.93:
                self._later(self._rnd.uniform(1.0, 2.2 + 1.8 * hops), self._routing(pid, destinationId, hops))
        elif portNum == portnums_pb2.PortNum.TRACEROUTE_APP:
            mid, out, back = ROUTES.get(destinationId, ([], [DIRECT[destinationId][0]], [DIRECT[destinationId][1]])
                                        if destinationId in DIRECT else ([], [0.0], [0.0]))
            jit = lambda v: round((v + self._rnd.uniform(-1.5, 1.5)) * 4)  # noqa: E731  (firmware sends dB * 4)
            self._later(self._rnd.uniform(2.5, 4 + 3 * hops), {
                "id": next(self._ids), "from": _num(destinationId), "fromId": destinationId, "to": _num(SELF_ID),
                "toId": SELF_ID, "hopStart": 3, "hopLimit": 3 - hops,
                "decoded": {"portnum": "TRACEROUTE_APP", "requestId": pid, "traceroute": {
                    "route": [_num(x) for x in mid], "snrTowards": [jit(v) for v in out],
                    "routeBack": [_num(x) for x in reversed(mid)], "snrBack": [jit(v) for v in back]}}})
        elif portNum == portnums_pb2.PortNum.POSITION_APP:
            lat, lon = _pos(destinationId)
            self._later(self._rnd.uniform(2, 6), {
                "id": next(self._ids), "from": _num(destinationId), "fromId": destinationId, "to": _num(SELF_ID),
                "toId": SELF_ID, "hopStart": 3, "hopLimit": 3 - hops,
                "decoded": {"portnum": "POSITION_APP", "position": {"latitude": lat, "longitude": lon, "altitude": 185}}})
        return SimpleNamespace(id=pid)


def _link_from(nid: str, rnd: random.Random) -> tuple[float, int]:
    """SNR/RSSI with which a packet from nid reaches us (the last hop's quality)."""
    if nid in DIRECT:
        _, snr, rssi = DIRECT[nid]
    else:
        relay = BY_ID[nid][8] if nid in BY_ID else None
        _, snr, rssi = DIRECT.get(relay, (0, 0.0, -110))
    return round(snr + rnd.uniform(-1.25, 1.25), 2), int(rssi + rnd.randint(-3, 3))


CHATTER = [
    "Anyone near Union Park? Testing a new antenna", "Heard the Loop relay loud and clear from Pilsen",
    "Rain moving in off the lake, stay dry everyone", "Good morning from Chinatown!",
    "Mesh check from the Blue Line, getting packets at Racine", "Solar node holding 90% today",
    "Who's running the Streeterville router? Great coverage up here", "Bike ride down the lakefront, tracker on",
]


class DemoRadio(RadioManager):
    """A RadioManager that never opens a serial port: it is "connected" to the simulated mesh."""

    # shown instead of this computer's real serial ports
    demo_ports = [{"device": "DEMO", "description": "Simulated Heltec V3 (CP210x USB to UART Bridge)", "vid": 0x10C4,
                   "pid": 0xEA60, "likely_meshtastic": True, "chip": "Silicon Labs CP210x"}]

    def start(self) -> None:
        self._subscribed = True          # don't listen to meshtastic's global pubsub
        self._connect_fake()
        threading.Thread(target=self._send_loop, name="radio-send", daemon=True).start()
        threading.Thread(target=self._chatter_loop, name="demo-chatter", daemon=True).start()

    def _connect_fake(self) -> None:
        self.iface = _FakeInterface(self)
        self.port, self.my_num, self.my_id = "DEMO", _num(SELF_ID), SELF_ID
        self.connected_at = self.last_rx = time.time()
        self.db.upsert_node(SELF_ID, is_self=1, last_seen=time.time())
        self._set_state("connected")

    def release(self, paused: bool = True) -> dict:
        if paused:
            self.iface = None
            self._set_state("paused", "Serial port released (demo: nothing to flash). Press Reconnect when done.")
        else:
            self._connect_fake()
        return self.status()

    def _chatter_loop(self) -> None:
        rnd = random.Random()
        pid = itertools.count(rnd.randint(0x10000000, 0x7FFFFFFF))
        while not self._stop.wait(rnd.uniform(20, 45)):
            if self.iface is None:
                continue
            nid = rnd.choice(NODES)[0]
            hops = BY_ID[nid][7]
            snr, rssi = _link_from(nid, rnd)
            pkt = {"id": next(pid), "from": _num(nid), "fromId": nid, "to": 0xFFFFFFFF, "toId": "^all",
                   "rxTime": time.time(), "hopStart": 3, "hopLimit": 3 - hops, "rxSnr": snr, "rxRssi": rssi}
            if hops == 1:
                pkt["relayNode"] = _num(BY_ID[nid][8]) & 0xFF
            r = rnd.random()
            if r < 0.06:
                pkt["decoded"] = {"portnum": "TEXT_MESSAGE_APP", "text": rnd.choice(CHATTER)}
            elif r < 0.3 and nid in MOBILE:
                lat, lon = _pos(nid)
                pkt["decoded"] = {"portnum": "POSITION_APP", "position": {
                    "latitude": lat + rnd.uniform(-.004, .004), "longitude": lon + rnd.uniform(-.004, .004), "altitude": 180}}
            else:
                pkt["decoded"] = {"portnum": "TELEMETRY_APP", "telemetry": {"deviceMetrics": _metrics(nid, time.time(), rnd)}}
            self._on_receive(pkt, interface=self.iface)


def _metrics(nid: str, t: float, rnd: random.Random) -> dict:
    i = [n[0] for n in NODES].index(nid)
    hour = time.localtime(t).tm_hour + time.localtime(t).tm_min / 60
    if nid == "!de301a2b":                                     # solar: charges by day
        batt = int(78 + 16 * max(0.0, min(1.0, (hour - 7) / 8)) - 10 * max(0.0, (hour - 18) / 6))
    elif nid in ("!de30a1b2", "!de30c3d4", "!de307019", "!de307016"):
        batt = 100                                              # mains powered
    else:
        batt = max(9, 92 - int(((t / 3600) * (1.1 + i % 4 * 0.6)) % 75))
    return {"batteryLevel": batt, "voltage": round(3.45 + batt / 100 * 0.75, 2),
            "channelUtilization": round(6 + 9 * rnd.random() + 4 * (12 < hour < 22), 1),
            "airUtilTx": round(rnd.uniform(0.2, 2.8), 2), "uptimeSeconds": int(86400 * (2 + i % 5) + t % 86400)}


# ---------------------------------------------------------------- history
def seed(core) -> None:
    """Fill the (fresh) demo database with 48 h of simulated history."""
    from .db import Settings
    from .health import weakest_hop
    from .processor import PacketProcessor
    from .responders.canned import DEFAULT_PHRASES
    from .responders.topics import REDIRECTS

    db, settings, rnd = core.db, core.settings, random.Random(7)
    if db.one("SELECT COUNT(*) n FROM nodes WHERE node_id<>?", (SELF_ID,))["n"]:
        return
    settings.set("home_lat", HOME[0])
    settings.set("home_lon", HOME[1])
    settings.set("home_alt", HOME[2])
    settings.set("ollama_model", "llama3.2:1b")
    core.modes.set_auto_mode("llm")
    prompt = Settings.DEFAULTS["ollama_system_prompt"]

    proc = PacketProcessor(db, core.bus, lambda: SELF_ID)  # no on_dm: history must not trigger replies
    db.upsert_node(SELF_ID, long_name=SELF_LONG, short_name=SELF_SHORT, hw_model="HELTEC_V3", role="CLIENT",
                   is_self=1, lat=HOME[0], lon=HOME[1], alt=HOME[2], last_seen=time.time())
    now = time.time()
    ids = itertools.count(100000)

    def pkt(nid, t, decoded, to="^all", hops=None, **extra):
        n = BY_ID[nid]
        hops = n[7] if hops is None else hops
        snr, rssi = _link_from(nid, rnd)
        p = {"id": next(ids), "from": _num(nid), "fromId": nid, "to": 0xFFFFFFFF if to == "^all" else _num(to),
             "toId": to, "rxTime": t, "hopStart": 3, "hopLimit": 3 - hops, "rxSnr": snr, "rxRssi": rssi,
             "decoded": decoded, **extra}
        if hops == 1 and n[8]:
            p["relayNode"] = _num(n[8]) & 0xFF
        proc.handle(p)
        return p

    # nodes, telemetry, positions
    for nid, ln, sn, dla, dlo, hw, role, hops, relay, group in NODES:
        pkt(nid, now - 47 * 3600, {"portnum": "NODEINFO_APP", "user": {"id": nid, "longName": ln, "shortName": sn,
                                                                         "hwModel": hw, "role": role}})
        for k in range(48):
            t = now - 3600 * (47 - k) - rnd.randint(60, 900)
            tel = {"deviceMetrics": _metrics(nid, t, rnd)}
            if nid in ENV:
                hour = time.localtime(t).tm_hour
                tel["environmentMetrics"] = {"temperature": round(2 + 6 * (1 - abs(hour - 15) / 12) + rnd.uniform(-.5, .5), 1),
                                             "relativeHumidity": round(55 + 20 * rnd.random(), 1),
                                             "barometricPressure": round(1014 + 4 * rnd.random(), 1)}
            pkt(nid, t, {"portnum": "TELEMETRY_APP", "telemetry": tel})
            if k % (2 if nid in MOBILE else 8) == 0:
                lat, lon = _pos(nid)
                wob = 0.006 if nid in MOBILE else 0.0
                pkt(nid, t + 5, {"portnum": "POSITION_APP", "position": {
                    "latitude": lat + rnd.uniform(-wob, wob), "longitude": lon + rnd.uniform(-wob, wob),
                    "altitude": 180 + rnd.randint(0, 40) + (120 if role == "ROUTER" else 0)}})
    # one node on the edge of range, last heard a while ago
    db.execute("UPDATE nodes SET last_seen=? WHERE node_id='!de307016'", (now - 5.5 * 3600,))

    for nid, *_rest in NODES:
        if BY_ID[nid][9] == "mine":
            db.set_node_flags(nid, is_mine=True, priority={"!de30a1b2": 3, "!de30c3d4": 2}.get(nid, 1))
        elif BY_ID[nid][9] == "friend":
            db.set_node_flags(nid, is_friend=True)
    db.set_node_flags("!de301a2b", notes="Solar panel on the field house roof. 6 W panel, 2x18650.")

    # NeighborInfo from my relays
    for src, nbrs in (("!de30c3d4", [("!de307019", 4.5), ("!de307012", -2.0), ("!de30e5f6", 6.0), ("!de30701a", -1.5)]),
                      ("!de30a1b2", [("!de301a2b", -7.5), ("!de307013", 3.25), ("!de30701b", -0.5)]),
                      ("!de30e5f6", [("!de307017", 4.0), ("!de307015", 1.75)]),
                      ("!de307013", [("!de307018", -3.5)]), ("!de307017", [("!de307016", -6.0)])):
        pkt(src, now - 2.2 * 3600, {"portnum": "NEIGHBORINFO_APP", "neighborinfo": {
            "nodeId": _num(src), "neighbors": [{"nodeId": _num(n), "snr": s} for n, s in nbrs]}})

    # link checks: my nodes every 30 min (ping direct nodes, traceroute relayed ones), friends every 6 h.
    # Rows are collected first and written in time order, like the real scheduler would.
    probe_rows: list[dict] = []

    def add_probe(t, nid, kind, trigger, status, error=None):
        hops = BY_ID[nid][7]
        row = {"time": t, "node_id": nid, "kind": kind, "trigger": trigger, "packet_id": next(ids),
               "status": status, "relayed": int(hops > 0), "done_time": t + rnd.uniform(1, 5), "error": error}
        if status == "ok" and kind == "ping":
            snr, rssi = _link_from(nid, rnd)
            row.update(rtt_s=round(rnd.uniform(0.9, 1.8) + 1.2 * hops, 2), hops=hops, snr=snr, rssi=rssi)
        elif status == "ok":
            mid, out, back = ROUTES.get(nid) or ([], [DIRECT[nid][0]], [DIRECT[nid][1]])
            j = lambda v: round((v + rnd.uniform(-1.25, 1.25)) * 4) / 4  # noqa: E731
            route = {"route": [SELF_ID, *mid, nid], "route_back": [nid, *reversed(mid), SELF_ID],
                     "snr_towards": [j(v) for v in out], "snr_back": [j(v) for v in back]}
            w = weakest_hop(route) or {}
            row.update(hops=len(mid), snr=w.get("snr"), weak_from=w.get("from"), weak_to=w.get("to"), route=json.dumps(route))
            # the processor records the hops as traceroute links, like a real answer would
            fwd, bk = route["route"], route["route_back"]
            for a, b, s in zip(fwd, fwd[1:], route["snr_towards"]):
                db.upsert_link(a, b, "traceroute", s, t)
            for a, b, s in zip(bk, bk[1:], route["snr_back"]):
                db.upsert_link(a, b, "traceroute", s, t)
            db.execute("INSERT INTO traceroutes(time,target,route,route_back) VALUES(?,?,?,?)",
                       (t, nid, json.dumps(fwd), json.dumps(bk)))
        probe_rows.append(row)

    gap_start = now - 9.2 * 3600
    for slot in range(48, 0, -1):
        t0 = now - slot * 1800 + 120
        if gap_start - 1800 < t0 < gap_start + 600:
            continue
        for i, nid in enumerate(["!de30a1b2", "!de30c3d4", "!de30e5f6", "!de301a2b"]):
            t = t0 + i * 25
            kind = "ping" if BY_ID[nid][7] == 0 else "traceroute"
            fail = slot > 1 and ((nid == "!de30e5f6" and rnd.random() < 0.18) or (nid == "!de301a2b" and rnd.random() < 0.12))
            if fail:
                add_probe(t, nid, kind, "scheduled", "timeout" if kind == "traceroute" else "failed:MAX_RETRANSMIT",
                          "no answer in 120 s" if kind == "traceroute" else "MAX_RETRANSMIT")
            else:
                add_probe(t, nid, kind, "scheduled", "ok")
    add_probe(gap_start - 60, "!de301a2b", "traceroute", "scheduled", "abandoned", "interrupted by a LoRaRead restart")
    add_probe(now - 3.1 * 3600, "!de30e5f6", "traceroute", "manual", "ok")   # direct traceroute: both directions
    for h in (40, 34, 28, 22, 16, 10, 4):
        add_probe(now - h * 3600, "!de303c4d", "ping", "scheduled", "ok")
        add_probe(now - h * 3600 + 40, "!de305e6f", "traceroute", "scheduled", "timeout" if h == 22 else "ok",
                  "no answer in 120 s" if h == 22 else None)
    for row in sorted(probe_rows, key=lambda r: r["time"]):
        db.execute(f"INSERT INTO probes({','.join(row)}) VALUES({','.join('?' * len(row))})", list(row.values()))
    db.add_gap(gap_start, gap_start + 7 * 60, "host PC was asleep / suspended")

    # conversations
    def say(nid, t, text, to="^all"):
        return pkt(nid, t, {"portnum": "TEXT_MESSAGE_APP", "text": text}, to=to)["id"]

    def out(t, to, text, source, status="acked", channel=0):
        return db.insert_message(packet_id=next(ids), rx_time=t, direction="out", from_id=SELF_ID, to_id=to,
                                 channel=channel, is_dm=int(to != "^all"), text=text, status=status, source=source)

    def dm_row(pid, nid):
        return db.one("SELECT id FROM messages WHERE packet_id=? AND from_id=?", (pid, nid))["id"]

    for j, (nid, text) in enumerate([
            ("!de307019", "Streeterville router is back up after the firmware update"),
            ("!de303c4d", "Good morning from Chinatown! 5x5 to the UIC base"),
            ("!de307011", "Rolling down the lakefront trail, tracker is on if anyone wants to watch"),
            ("!de307014", "Little Italy cafe node online, free coffee for mesh folks (kidding)"),
            ("!de30701a", "Anyone hear me from Bronzeville? new antenna"),
            ("!de30c3d4", "Loop relay check: who hears me?"),
            ("!de307013", "Heard you Loop, -2 dB from Bridgeport"),
            ("!de307012", "Navy Pier handheld, surprisingly good from the end of the pier"),
            ("!de307015", "Ukrainian Village checking in via West Loop"),
            ("!de305e6f", "Hyde Park router here, 3 hops to UIC tonight"),
            ("!de307018", "McKinley Park sensor: 3.4 C, wind picking up"),
            ("!de307017", "Wicker Park rover on the move"),
    ]):
        say(nid, now - 11 * 3600 + j * 2700 + rnd.randint(0, 600), text)
    out(now - 6.5 * 3600, "^all", "UIC base station logging the mesh. DMs get a friendly auto-reply.", "manual")

    llm = core.dispatcher.llm_log
    host = "http://127.0.0.1:11434"

    def llm_call(t, nid, msg_id, text, reply, history=(), kind="dm", status="ok", error=None, outcome="sent",
                 stats=None, latency=None):
        msgs = [{"role": "system", "content": prompt}, *history, {"role": "user", "content": text}]
        cid = llm.start(kind=kind, peer_id=nid, msg_id=msg_id, prompt=text, host=host if kind != "command" else "",
                        model="llama3.2:1b" if kind != "command" else "",
                        request={} if kind == "command" else {"messages": msgs, "options": {"num_predict": 120}})
        latency = latency if latency is not None else round(rnd.uniform(1.9, 3.1), 2)
        base = {"total_s": latency - 0.05, "load_s": 0.02, "prompt_tokens": 150 + 20 * len(history),
                "prompt_s": round(1.2 + 0.15 * len(history), 2), "reply_tokens": len((reply or "").split()) + 6,
                "reply_s": round(latency - 1.3, 2), "done_reason": "stop", "trimmed": False,
                "bytes": len((reply or "").encode()), "raw_bytes": len((reply or "").encode()), "retry": None, "blocked": None}
        fields = dict(time=t, done_time=t + latency, status=status, latency_s=latency,
                      http_status=200 if status == "ok" and kind != "command" else None,
                      response=reply, reply=reply, outcome=outcome, sent_text=reply if outcome == "sent" else None)
        if kind == "command":
            fields.update(latency_s=0, done_time=t)
        elif status == "ok":
            fields["stats"] = {**base, **(stats or {})}
        if error:
            fields.update(error=error, response=None, reply=None)
        llm.update(cid, **fields)

    def thread(nid, start, turns):
        """turns: (incoming text, reply text, source, extra) ...; returns nothing, writes messages + LLM console rows."""
        t = start
        history = []
        for text, reply, source, extra in turns:
            pid = say(nid, t, text, to=SELF_ID)
            mid = dm_row(pid, nid)
            extra = extra or {}
            status = extra.get("status", "replied")
            db.update_message(mid, reply_status=status)
            delay = rnd.uniform(3, 5)
            if source == "llm":
                llm_call(t + 0.4, nid, mid, text, reply, history=list(history), stats=extra.get("stats"))
            elif source == "cmd":
                llm_call(t + 0.2, nid, mid, text, reply, kind="command")
            elif source == "fallback":
                llm_call(t + 0.4, nid, mid, text, None, status="error", outcome="canned_fallback", latency=45.0,
                         error=f"Ollama not reachable at {host} (timed out). Is Ollama running?")
                llm.update(db.one("SELECT MAX(id) i FROM llm_calls")["i"], sent_text=reply)
                source = "auto"
            if reply:
                out(t + delay, nid, reply, source)
            history += [{"role": "user", "content": text}, {"role": "assistant", "content": reply or ""}]
            t += rnd.uniform(90, 300)

    thread("!de307011", now - 5.2 * 3600, [
        ("hey base! riding the lakefront, wind is wild today", "That sounds like a workout! I hope the wind is at your back for the ride home.", "llm", None),
        ("haha it was not. what's your favorite season?", "Fall, for sure! Crunchy leaves, cool air, and the lake looks amazing in October. What's yours?", "llm", None),
        ("summer, beach days at north ave", "Beach days are hard to beat! Sand, sun, and a cold drink by the lake sounds perfect.", "llm",
         {"stats": {"retry": {"first_reply": "That sounds like a workout!", "repeated": "That sounds like a workout! I hope the wind...",
                              "used_second": True, "messages": 2}}}),
    ])
    thread("!de307012", now - 3.6 * 3600, [
        ("anyone copy? first time on the mesh", "Copy loud and clear! Welcome to the Chicago mesh. What got you into radios?", "llm", None),
        ("saw a video about meshtastic and bought a t-deck", "Nice pick, the T-Deck's keyboard makes texting so easy. Have fun exploring!", "llm", None),
    ])
    thread("!de307014", now - 2.4 * 3600, [
        ("do you have a crush on anyone at the cafe", REDIRECTS[0], "llm", {"stats": {"blocked": {"where": "dm", "matched": "crush"}}}),
        ("ok ok. best pastry in little italy?", "I'd go with a cannoli, crispy shell and sweet filling! Do you have a favorite bakery?", "llm", None),
    ])
    thread("!de307013", now - 7.8 * 3600, [("testing from bridgeport", DEFAULT_PHRASES[0], "fallback", None)])
    thread("!de30e5f6", now - 1.6 * 3600, [
        ("status", None, "cmd", None),
    ])
    thread("!de30701b", now - 0.9 * 3600, [
        ("walking past douglas park, can you hear me?", "I hear you! Enjoy the walk, the park is lovely this time of year.", "llm", None),
    ])
    pid = say("!de30701b", now - 0.9 * 3600 + 3, "also is the pond frozen yet", to=SELF_ID)
    db.update_message(dm_row(pid, "!de30701b"), reply_status="batched")
    # the status command answer comes from the real code, with this simulated network
    try:
        answer = core.netstatus.command_reply("status") or ""
    except Exception:
        answer = ""
    answer = answer or "UICB ok. PLSN 5/5, LOOP 4/5, WLHH 2/5, GRFD 2/5. Gaps 24h: 1."
    m = db.one("SELECT id, rx_time FROM messages WHERE from_id='!de30e5f6' AND text='status'")
    out(m["rx_time"] + 2, "!de30e5f6", answer, "cmd")
    c = db.one("SELECT MAX(id) i FROM llm_calls WHERE kind='command'")["i"]
    llm.update(c, response=answer, reply=answer, sent_text=answer)
    # a Settings test of the model
    llm_call(now - 0.4 * 3600, None, None, "Hey, are you there?", "Hi there! I'm here and ready to chat. What's on your mind today?",
             kind="test", outcome="test")

    # the radio's change log
    for dt, scope, field, old, new in ((46.5, "local", "lora.region", "UNSET", "US"), (46.5, "owner", "long_name", "Meshtastic 0001", SELF_LONG),
                                       (46.4, "module", "neighbor_info.enabled", False, True), (30.0, "local", "position.fixed_position", False, True)):
        db.execute("INSERT INTO settings_log(time,scope,field,old,new) VALUES(?,?,?,?,?)",
                   (now - dt * 3600, scope, field, json.dumps(old), json.dumps(new)))
    log.info("demo: seeded %d nodes around UIC, Chicago", len(NODES))
