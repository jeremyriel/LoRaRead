import time
import zipfile

from loraread.exporters import FORMATS, export
from loraread.geo import haversine_km
from loraread.processor import num_to_id
from loraread.responders.base import ReplyContext, truncate_bytes
from loraread.responders.canned import DEFAULT_PHRASES, CannedResponder

from .conftest import MY_ID, text_packet


def test_twenty_phrases_fit():
    assert len(DEFAULT_PHRASES) == 20
    assert len(set(DEFAULT_PHRASES)) == 20
    assert all(len(p.encode()) < 200 for p in DEFAULT_PHRASES)


def test_dm_gets_exactly_one_reply_to_sender_only(stack):
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "hello node", 1))
    sent = stack["sender"].sent
    assert len(sent) == 1
    assert sent[0]["dest"] == "!bbbb0002"
    assert sent[0]["text"] in DEFAULT_PHRASES
    assert sent[0]["source"] == "auto"
    assert sent[0]["reply_to"] == 1
    row = stack["db"].query("SELECT * FROM messages")[0]
    assert row["is_dm"] == 1 and row["direction"] == "in" and row["hops"] == 0


def test_broadcast_logged_never_replied(stack):
    stack["proc"].handle(text_packet("!bbbb0002", "^all", "hi longfast", 2, hop_start=3, hop_limit=1))
    assert stack["sender"].sent == []
    row = stack["db"].query("SELECT * FROM messages")[0]
    assert row["is_dm"] == 0 and row["channel"] == 0 and row["hops"] == 2


def test_duplicate_packets_ignored(stack):
    p = text_packet("!bbbb0002", MY_ID, "dup", 3)
    stack["proc"].handle(p)
    stack["proc"].handle(p)
    assert len(stack["db"].query("SELECT * FROM messages")) == 1
    assert len(stack["sender"].sent) == 1


def test_cooldown_defers_instead_of_dropping(stack):
    db, disp, sent, clock = stack["db"], stack["disp"], stack["sender"].sent, stack["clock"]
    stack["settings"].set("reply_cooldown_s", 30)
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "1", 10))
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "2", 11))
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "3", 12))
    stack["proc"].handle(text_packet("!cccc0003", MY_ID, "x", 13))
    assert [s["dest"] for s in sent] == ["!bbbb0002", "!cccc0003"]
    status = {r["text"]: r["reply_status"] for r in db.query("SELECT text, reply_status FROM messages WHERE direction='in'")}
    assert status == {"1": "replied", "2": "batched", "3": "deferred", "x": "replied"}
    assert disp.flush_due() == 0          # still inside cooldown
    clock.t += 31
    assert disp.flush_due() == 1          # one reply covers the burst
    assert len(sent) == 3 and sent[-1]["dest"] == "!bbbb0002" and sent[-1]["reply_to"] == 12
    assert db.query("SELECT reply_status FROM messages WHERE text='3'")[0]["reply_status"] == "replied"


def test_deferred_reply_dropped_if_manual_taken(stack):
    stack["settings"].set("reply_cooldown_s", 30)
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "1", 10))
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "2", 11))
    stack["modes"].enter_manual()
    stack["clock"].t += 31
    stack["disp"].flush_due()
    assert len(stack["sender"].sent) == 1
    assert stack["db"].query("SELECT reply_status FROM messages WHERE text='2'")[0]["reply_status"] == "skipped:manual"


def test_manual_and_off_modes_suppress_replies(stack):
    stack["modes"].enter_manual()
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "x", 20))
    stack["modes"].exit_manual()
    stack["modes"].set_auto_mode("off")
    stack["proc"].handle(text_packet("!cccc0003", MY_ID, "y", 21))
    assert stack["sender"].sent == []
    rows = stack["db"].query("SELECT text, reply_status FROM messages ORDER BY id")
    assert [r["reply_status"] for r in rows] == ["skipped:manual", "skipped:off"]


def test_reply_filter_limits_auto_replies_to_my_nodes_and_friends(stack):
    db, settings, proc = stack["db"], stack["settings"], stack["proc"]
    db.upsert_node("!bbbb0002", long_name="Mine")
    db.upsert_node("!cccc0003", long_name="Friend")
    db.upsert_node("!dddd0004", long_name="Stranger")
    db.set_node_flags("!bbbb0002", is_mine=True)
    db.set_node_flags("!cccc0003", is_friend=True)
    pid = 100
    expected = {"all": {"!bbbb0002", "!cccc0003", "!dddd0004"},
                "mine_friends": {"!bbbb0002", "!cccc0003"}, "mine": {"!bbbb0002"}}
    for flt, allowed in expected.items():
        settings.set("reply_filter", flt)
        stack["sender"].sent.clear()
        for peer in ("!bbbb0002", "!cccc0003", "!dddd0004"):
            stack["clock"].t += 60                      # past the per-sender cooldown
            pid += 1
            proc.handle(text_packet(peer, MY_ID, f"hi {flt}", pid))
            row = db.one("SELECT reply_status FROM messages WHERE packet_id=?", (pid,))
            assert row["reply_status"] == ("replied" if peer in allowed else "skipped:filter"), (flt, peer)
        assert {s["dest"] for s in stack["sender"].sent} == allowed


def test_llm_falls_back_to_canned(stack):
    stack["settings"].set("ollama_host", "http://127.0.0.1:1")  # nothing listening
    stack["settings"].set("ollama_timeout_s", 1)
    stack["modes"].set_auto_mode("llm")
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "hey", 30))
    assert len(stack["sender"].sent) == 1
    assert stack["sender"].sent[0]["source"] == "auto"


def test_manual_idle_timeout(stack):
    m, clock = stack["modes"], stack["clock"]
    m.enter_manual()
    clock.t += 599
    assert not m.tick() and m.manual
    m.touch()
    clock.t += 599
    assert not m.tick()
    clock.t += 2
    assert m.tick() and not m.manual
    assert any(e["type"] == "mode" and "idle_timeout" in e["data"]["reason"] for e in stack["bus"].events)


def test_canned_no_immediate_repeat():
    r = CannedResponder(["a", "b"])
    ctx = ReplyContext(peer_id="!x", peer_name="x", text="hi")
    seq = [r.reply(ctx) for _ in range(10)]
    assert all(seq[i] != seq[i + 1] for i in range(9))


def test_truncate_bytes_utf8():
    s = "é" * 150  # 300 bytes
    t = truncate_bytes(s, 200)
    assert len(t.encode()) <= 200 and t.endswith("...")


def test_haversine():
    # Paris -> London ~ 344 km
    assert 340 < haversine_km(48.8566, 2.3522, 51.5074, -0.1278) < 348


def test_num_to_id():
    assert num_to_id(0xFFFFFFFF) == "^all"
    assert num_to_id(0x1234) == "!00001234"


def test_position_telemetry_neighbor_traceroute(stack):
    proc, db = stack["proc"], stack["db"]
    base = {"from": 0xBBBB0002, "fromId": "!bbbb0002", "to": 0xFFFFFFFF, "toId": "^all", "hopStart": 3, "hopLimit": 3}
    proc.handle({**base, "id": 100, "decoded": {"portnum": "POSITION_APP",
                                                "position": {"latitude": 40.0, "longitude": -75.0, "altitude": 10}}})
    proc.handle({**base, "id": 101, "decoded": {"portnum": "TELEMETRY_APP", "telemetry": {
        "deviceMetrics": {"batteryLevel": 77, "voltage": 3.9, "channelUtilization": 12.5}}}})
    proc.handle({**base, "id": 102, "decoded": {"portnum": "NODEINFO_APP", "user": {
        "id": "!bbbb0002", "longName": "Bee", "shortName": "BEE", "hwModel": "HELTEC_V3"}}})
    proc.handle({**base, "id": 103, "decoded": {"portnum": "NEIGHBORINFO_APP", "neighborinfo": {
        "nodeId": 0xBBBB0002, "neighbors": [{"nodeId": 0xCCCC0003, "snr": 5.25}]}}})
    proc.handle({"from": 0xDDDD0004, "fromId": "!dddd0004", "to": int(MY_ID[1:], 16), "toId": MY_ID, "id": 104,
                 "decoded": {"portnum": "TRACEROUTE_APP", "requestId": 55, "traceroute": {
                     "route": [0xBBBB0002], "snrTowards": [20, 12], "routeBack": [0xBBBB0002], "snrBack": [8, 4]}}})
    n = db.get_node("!bbbb0002")
    assert n["lat"] == 40.0 and n["battery"] == 77 and n["long_name"] == "Bee" and n["hops_away"] == 0
    links = {(l["from_id"], l["to_id"], l["source"]) for l in db.list_links()}
    assert ("!bbbb0002", MY_ID, "direct") in links
    assert ("!cccc0003", "!bbbb0002", "neighborinfo") in links
    assert (MY_ID, "!bbbb0002", "traceroute") in links and ("!bbbb0002", "!dddd0004", "traceroute") in links
    tr = db.list_traceroutes()[0]
    assert tr["route"] == [MY_ID, "!bbbb0002", "!dddd0004"]
    assert len(db.telemetry_series("!bbbb0002")) == 1


def test_ack_status(db, bus):
    from loraread.config import DEFAULTS
    from loraread.radio import RadioManager

    rm = RadioManager(DEFAULTS, db, bus)
    rm.my_id = MY_ID
    mid = db.insert_message(packet_id=999, rx_time=time.time(), direction="out", from_id=MY_ID, to_id="!bbbb0002",
                            channel=0, is_dm=1, text="x", status="sent", source="manual")
    rm._on_ack(999, MY_ID, None)
    assert db.get_message(mid)["status"] == "relayed"
    rm._on_ack(999, "!bbbb0002", None)
    assert db.get_message(mid)["status"] == "acked"


def test_exports_all_formats(stack, tmp_path):
    proc = stack["proc"]
    proc.handle(text_packet("!bbbb0002", MY_ID, "hello <b>&</b> ünïcode", 1))
    proc.handle(text_packet("!bbbb0002", "^all", "on longfast", 2))
    for fmt in FORMATS:
        for conv in ("dm:!bbbb0002", "ch:0", "all"):
            p = export(stack["db"], conv, fmt, tmp_path / conv.replace(":", "_").replace("!", ""), MY_ID)
            assert p.exists() and p.stat().st_size > 0
            if fmt == "docx":
                assert zipfile.is_zipfile(p)
            if fmt == "pdf":
                assert p.read_bytes()[:4] == b"%PDF"
            if fmt in ("md", "txt", "csv") and conv == "dm:!bbbb0002":
                assert "ünïcode" in p.read_text(encoding="utf-8-sig")


def test_api_smoke(stack, tmp_path):
    from fastapi.testclient import TestClient

    from loraread.config import DEFAULTS
    from loraread.radio import RadioManager
    from loraread.web.app import create_app

    class Core:  # minimal stand-in for LoRaRead without starting radio threads
        pass

    core = Core()
    core.db, core.bus, core.settings, core.modes = stack["db"], stack["bus"], stack["settings"], stack["modes"]
    core.radio = RadioManager(DEFAULTS, stack["db"], stack["bus"])
    core.export_dir = tmp_path
    core.home = lambda: (40.0, -75.0)
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "hi", 1))
    with TestClient(create_app(core, ["127.0.0.1"], 39517)) as c:
        assert c.get("/").status_code == 200
        # page carries the UI version it was built from; status reports the server's (Ctrl+F5 reminder)
        ver = c.get("/api/status").json()["ui_version"]
        assert f'name="ui-version" content="{ver}"' in c.get("/").text and "__UI_VERSION__" not in c.get("/").text
        assert c.get("/static/app.js").headers["cache-control"] == "no-cache"   # UI updates show without a hard refresh
        assert "cache-control" not in c.get("/api/status").headers
        assert c.get("/api/status").json()["radio"]["state"] == "starting"
        assert len(c.get("/api/nodes").json()) >= 1
        assert c.get("/api/conversations").json()
        assert c.get("/api/graph").status_code == 200
        # transmit requires manual mode
        assert c.post("/api/send", json={"text": "x"}).status_code == 409
        c.post("/api/mode", json={"manual": True})
        assert c.get("/api/status").json()["mode"]["manual"] is True
        r = c.post("/api/settings", json={"home_lat": "41.5", "reply_cooldown_s": 10})
        assert r.json()["home_lat"] == 41.5
        r = c.get("/api/export", params={"conv": "all", "fmt": "csv"})
        assert r.status_code == 200 and b"hi" in r.content
        with c.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "hello"


def test_radioconfig_describe_and_set():
    from meshtastic.protobuf import localonly_pb2

    from loraread import radioconfig

    class Node:
        localConfig = localonly_pb2.LocalConfig()
        moduleConfig = localonly_pb2.LocalModuleConfig()
        written = []

        def writeConfig(self, name):
            self.written.append(name)

        def beginSettingsTransaction(self):
            self.written.append("begin")

        def commitSettingsTransaction(self):
            self.written.append("commit")

        def setOwner(self, long_name=None, short_name=None):
            self.written.append(("owner", long_name, short_name))

    class Iface:
        localNode = Node()

        def getMyUser(self):
            return {"longName": "Meshtastic 4090", "shortName": "4090"}

    iface = Iface()
    d = radioconfig.describe(iface)
    lora = {f["name"]: f for f in d["local"]["lora"]}
    assert lora["region"]["kind"] == "enum" and "US" in lora["region"]["options"]
    assert lora["hop_limit"]["kind"] == "int"
    assert "neighbor_info" in d["module"]
    applied = radioconfig.set_fields(iface, "local", "lora", {"region": "US", "hop_limit": "4", "tx_enabled": "true"})
    assert {a[0] for a in applied} == {"region", "hop_limit", "tx_enabled"}
    assert iface.localNode.written == ["begin", "lora", "commit"]
    assert iface.localNode.localConfig.lora.hop_limit == 4

    # blocked settings that could lock out a button-less radio
    import pytest
    with pytest.raises(ValueError):
        radioconfig.set_fields(iface, "local", "device", {"is_managed": True})
    assert {f["name"]: f for f in radioconfig.describe(iface)["local"]["device"]}["is_managed"].get("readonly")

    # quick setup: one transaction, owner + several sections
    iface.localNode.written.clear()
    summary = radioconfig.setup_summary(iface)
    assert summary["needs_region"] is False  # region was set to US above
    assert {f["key"] for f in summary["fields"]} >= {"region", "role", "neighbor_enabled", "device_telemetry"}
    applied = radioconfig.apply_setup(iface, {"region": "US", "role": "CLIENT", "neighbor_enabled": True,
                                              "device_telemetry": True, "device_interval": "1800"},
                                      long_name="Rooftop Base", short_name="ROOF")
    w = iface.localNode.written
    assert w[0] == "begin" and w[-1] == "commit" and ("owner", "Rooftop Base", "ROOF") in w
    assert set(w) >= {"neighbor_info", "telemetry"}
    assert "lora" not in w  # region already US above: unchanged sections are not rewritten
    assert iface.localNode.moduleConfig.telemetry.device_update_interval == 1800
    with pytest.raises(ValueError):
        radioconfig.apply_setup(iface, {}, short_name="TOOLONG")


def test_watchdog_detects_host_sleep_and_records_gap(db, bus, monkeypatch):
    import loraread.radio as radio_mod
    from loraread.config import DEFAULTS

    rm = radio_mod.RadioManager(DEFAULTS, db, bus)
    rm.iface = object()
    rm.connected_at = rm.last_rx = 1000.0
    clock = iter([1000.0, 1002.0, 4200.0])  # third tick: wall clock jumped ~53 min (PC slept)
    monkeypatch.setattr(radio_mod.time, "time", lambda: next(clock, 4200.0))
    rm._lost.wait = lambda t: False
    reason = rm._watch()
    assert "asleep" in reason and rm._gap_start == 1002.0
    rm._record_gap()
    g = db.list_gaps()[0]
    assert g["start"] == 1002.0 and g["end"] == 4200.0 and "asleep" in g["reason"]
    assert any(e["type"] == "gap" for e in bus.events)


def test_watchdog_detects_stale_link(db, bus, monkeypatch):
    import loraread.radio as radio_mod
    from loraread.config import DEFAULTS

    rm = radio_mod.RadioManager(DEFAULTS, db, bus)
    rm.iface = object()
    rm.connected_at = rm.last_rx = 1000.0
    t = [1000.0]

    def tick():
        t[0] += 2
        return t[0]

    monkeypatch.setattr(radio_mod.time, "time", tick)
    rm._lost.wait = lambda timeout: False
    assert "no data" in rm._watch()


def test_ollama_model_resolution():
    from loraread.responders.ollama import resolve_model

    assert resolve_model("llama3.2", ["llama3.2:1b"]) == "llama3.2:1b"           # the bug the user hit
    assert resolve_model("llama3.2", ["llama3.2:latest", "llama3.2:1b"]) == "llama3.2:latest"
    assert resolve_model("llama3.2:1b", ["llama3.2:1b"]) == "llama3.2:1b"
    assert resolve_model("llama3.2", ["llama3.2:1b", "llama3.2:3b"]) is None     # ambiguous -> explicit error
    assert resolve_model("gemma3:1b", ["llama3.2:1b"]) is None


# ---------------------------------------------------------------- link checks (ping / traceroute)
class _FakeIface:
    def __init__(self):
        self.sent, self._id = [], 5000

    def sendData(self, data, destinationId, portNum, wantAck=False, wantResponse=False, hopLimit=None):
        self._id += 1
        self.sent.append(dict(dest=destinationId, port=portNum, want_ack=wantAck, want_response=wantResponse))

        class P:
            pass
        p = P(); p.id = self._id
        return p


class _FakeRadio:
    def __init__(self):
        self.my_id, self.state, self.iface = MY_ID, "connected", _FakeIface()

    def submit(self, fn, tx=False):
        from concurrent.futures import Future
        f = Future()
        try:
            f.set_result(fn(self.iface))
        except Exception as e:  # pragma: no cover
            f.set_exception(e)
        return f


def _tester(stack):
    from loraread.health import LinkTester
    radio = _FakeRadio()
    return LinkTester(stack["db"], stack["settings"], stack["bus"], radio, clock=stack["clock"]), radio


def test_ping_ok_needs_ack_from_destination(stack):
    lt, radio = _tester(stack)
    pid = lt.probe("!bbbb0002")
    pkt = radio.iface._id
    assert radio.iface.sent[-1]["want_ack"] and radio.iface.sent[-1]["dest"] == "!bbbb0002"
    stack["clock"].t += 1
    assert lt.on_routing(pkt, MY_ID, None)               # implicit ack from a relay: not done yet
    row = lt.list("!bbbb0002")[0]
    assert row["status"] == "pending" and row["relayed"] == 1
    stack["clock"].t += 3
    assert lt.on_routing(pkt, "!bbbb0002", None, {"hops": 1, "snr": 6.5})
    row = lt.list("!bbbb0002")[0]
    assert row["id"] == pid and row["status"] == "ok" and row["rtt_s"] == 4.0 and row["hops"] == 1
    assert not lt.on_routing(12345, "!bbbb0002", None)    # unrelated ACK is left for messages


def test_ping_failure_and_timeout(stack):
    lt, radio = _tester(stack)
    lt.probe("!bbbb0002")
    lt.on_routing(radio.iface._id, MY_ID, "MAX_RETRANSMIT")
    assert lt.list("!bbbb0002")[0]["status"] == "failed:MAX_RETRANSMIT"
    lt.probe("!cccc0003")
    stack["clock"].t += 200
    lt.tick()
    assert lt.list("!cccc0003")[0]["status"] == "timeout"
    s = lt.summary()
    assert s["!bbbb0002"]["ok"] == 0 and s["!cccc0003"]["last"]["status"] == "timeout"
    assert s["!cccc0003"]["last_done"]["status"] == "timeout"
    lt.probe("!cccc0003")                        # in flight: last is pending, last_done keeps the result
    s = lt.summary()
    assert s["!cccc0003"]["last"]["status"] == "pending" and s["!cccc0003"]["last_done"]["status"] == "timeout"


def test_traceroute_probe_completes_from_processor(stack):
    lt, radio = _tester(stack)
    stack["proc"].on_traceroute = lt.on_traceroute
    lt.probe("!dddd0004", kind="traceroute")
    req = radio.iface._id
    stack["proc"].handle({"from": 0xDDDD0004, "fromId": "!dddd0004", "to": int(MY_ID[1:], 16), "toId": MY_ID, "id": 7,
                          "decoded": {"portnum": "TRACEROUTE_APP", "requestId": req, "traceroute": {
                              "route": [0xBBBB0002], "snrTowards": [20, 12], "routeBack": [], "snrBack": [8]}}})
    row = lt.list("!dddd0004")[0]
    assert row["status"] == "ok" and row["hops"] == 1 and row["route"]["route"][-1] == "!dddd0004"
    # recorded signal = weakest hop of the round trip (snrBack[0]=8 -> 2 dB: dddd -> me, heard by this radio)
    assert row["snr"] == 2.0 and (row["weak_from"], row["weak_to"]) == ("!dddd0004", MY_ID)
    assert lt.summary()["!dddd0004"]["last_trace"]["id"] == row["id"]


def test_ping_signal_counts_weaker_direction_from_traceroute():
    from loraread.netstatus import signal_of
    node = "!bbbb0002"
    ping = {"kind": "ping", "status": "ok", "node_id": node, "snr": 5.5, "rssi": -99, "hops": 0}
    direct = {"snr": -2.5, "weak_from": MY_ID, "weak_to": node,
              "route": {"route": [MY_ID, node], "route_back": [node, MY_ID]}}
    sg = signal_of(ping, direct, False, "LONG_FAST", MY_ID)
    assert sg["level"] == 3 and (sg["from"], sg["to"]) == (MY_ID, node) and sg["src"] is direct
    # a relayed route isn't the path a direct ping took, so it doesn't count for a direct node
    relayed = {"snr": -20.0, "route": {"route": [MY_ID, "!cccc0003", node], "route_back": [node, MY_ID]}}
    assert signal_of(ping, relayed, False, "LONG_FAST", MY_ID)["level"] == 5
    assert signal_of(ping, relayed, True, "LONG_FAST", MY_ID)["level"] == 1


def test_scheduled_checks_run_one_node_at_a_time(stack):
    db = stack["db"]
    for nid, hops in (("!bbbb0002", 0), ("!cccc0003", 1)):
        db.upsert_node(nid, last_seen=1.0, hops_away=hops)
        db.set_node_flags(nid, is_mine=True)
    lt, radio = _tester(stack)
    stack["clock"].t += 1000                      # past the first-run delay
    lt.tick()
    assert len(radio.iface.sent) == 1             # second node waits for the first
    lt.on_routing(radio.iface._id, radio.iface.sent[-1]["dest"], None)
    lt.tick()
    assert len(radio.iface.sent) == 2
    assert {r["trigger"] for r in lt.list()} == {"scheduled"}
    # default kind "auto": ping the node heard directly, traceroute the relayed one
    assert {r["node_id"]: r["kind"] for r in lt.list()} == {"!bbbb0002": "ping", "!cccc0003": "traceroute"}
    stack["settings"].set("probe_interval_min", 0)
    lt.on_routing(radio.iface._id, radio.iface.sent[-1]["dest"], None)
    stack["clock"].t += 10_000
    lt.tick()
    assert len(radio.iface.sent) == 2             # schedule off


def test_friends_are_checked_less_often_and_are_not_mine(stack):
    db = stack["db"]
    friend = "!cccc0003"
    db.upsert_node(friend, last_seen=1.0, hops_away=0)
    db.set_node_flags(friend, is_mine=True)
    db.set_node_flags(friend, is_friend=True)                     # one or the other, never both
    n = db.get_node(friend)
    assert (n["is_mine"], n["is_friend"]) == (0, 1)
    lt, radio = _tester(stack)
    assert lt.run_all() == []                                     # not part of "my nodes"
    stack["clock"].t += 1000
    lt.tick()
    assert len(radio.iface.sent) == 1                             # new friend is due at once
    lt.on_routing(radio.iface._id, friend, None)
    stack["clock"].t += 3600
    lt.tick()
    assert len(radio.iface.sent) == 1                             # not again within 6 h
    restarted = type(lt)(db, stack["settings"], stack["bus"], radio, clock=stack["clock"])
    stack["clock"].t += 1000
    restarted.tick()
    assert len(radio.iface.sent) == 1                             # a restart doesn't re-check early
    stack["clock"].t += 6 * 3600
    restarted.tick()
    assert len(radio.iface.sent) == 2
    restarted.on_routing(radio.iface._id, friend, None)
    stack["settings"].set("friend_probe_interval_min", 0)
    stack["clock"].t += 100_000
    restarted.tick()
    assert len(radio.iface.sent) == 2                             # off
    db.set_node_flags(friend, is_mine=True)
    assert db.get_node(friend)["is_friend"] == 0


def test_ping_api_works_outside_manual_mode(stack, tmp_path):
    from fastapi.testclient import TestClient

    from loraread.web.app import create_app

    class Core:
        pass

    lt, radio = _tester(stack)
    core = Core()
    core.db, core.bus, core.settings, core.modes = stack["db"], stack["bus"], stack["settings"], stack["modes"]
    core.radio, core.probes, core.export_dir, core.home = radio, lt, tmp_path, lambda: None
    with TestClient(create_app(core, ["127.0.0.1"], 39517)) as c:
        assert stack["modes"].manual is False
        assert c.post("/api/ping", json={"dest": "!bbbb0002"}).status_code == 200
        assert c.post("/api/traceroute", json={"dest": "!bbbb0002"}).status_code == 200
        assert c.post("/api/ping", json={"dest": "^all"}).status_code == 400
        assert c.post("/api/probes/run", json={}).status_code == 400      # no starred nodes
        assert len(c.get("/api/probes").json()) == 2
        assert "!bbbb0002" in c.get("/api/probes/summary").json()["nodes"]
        assert c.post("/api/settings", json={"probe_interval_min": 2}).status_code == 400
        assert c.post("/api/settings", json={"probe_interval_min": 15, "probe_kind": "traceroute"}).json()["probe_kind"] == "traceroute"


def test_mesh_links_between_my_nodes(stack):
    db = stack["db"]
    r1, r2 = "!bbbb0002", "!dddd0004"
    for nid in (r1, r2):
        db.upsert_node(nid, last_seen=1.0)
        db.set_node_flags(nid, is_mine=True)
    lt, radio = _tester(stack)
    stack["proc"].on_traceroute = lt.on_traceroute
    lt.probe(r2, kind="traceroute")
    # base -> r1 -> r2 and back; r2 heard r1 at -13.75 dB, r1 heard r2 at -17.75 dB; base hop SNR unknown (-128)
    stack["proc"].handle({"from": 0xDDDD0004, "fromId": r2, "to": int(MY_ID[1:], 16), "toId": MY_ID, "id": 9,
                          "decoded": {"portnum": "TRACEROUTE_APP", "requestId": radio.iface._id, "traceroute": {
                              "route": [0xBBBB0002], "snrTowards": [-128, -55], "routeBack": [0xBBBB0002],
                              "snrBack": [-71, 24]}}})
    links = lt.mesh_links()
    assert {(l["a"], l["b"]) for l in links} == {(r1, r2), tuple(sorted((MY_ID, r1)))}  # my nodes + this base station
    l = next(x for x in links if (x["a"], x["b"]) == (r1, r2))
    assert (l["a"], l["b"]) == (r1, r2)
    assert l["a_to_b"]["snr"] == -13.75 and l["b_to_a"]["snr"] == -17.75 and l["down_since"] is None
    assert db.one("SELECT snr FROM links WHERE from_id=? AND to_id=?", (MY_ID, r1))["snr"] is None  # unknown, not -32
    stack["clock"].t = __import__("time").time() + 10   # a later traceroute to r2 gets no answer -> hop reported down
    lt.probe(r2, kind="traceroute")
    stack["clock"].t += 200
    lt.tick()
    assert next(x for x in lt.mesh_links() if (x["a"], x["b"]) == (r1, r2))["down_since"] is not None
    # only the hop beyond the last node that still answers is down: r1 answers -> base <-> r1 stays up
    assert next(x for x in lt.mesh_links() if r2 not in (x["a"], x["b"]))["down_since"] is None
    row = lt.list(r2)[-1]                                      # the successful one: weakest hop is r2 -> r1
    assert row["snr"] == -17.75 and (row["weak_from"], row["weak_to"]) == (r2, r1)


def test_relay_and_neighborinfo_show_hops_between_my_nodes(stack):
    """r1 <-> r2 is visible even when our traceroutes go another way: r1 relaying r2's 1-hop packets, NeighborInfo."""
    import time as _t
    db, proc = stack["db"], stack["proc"]
    r1, r2, s2, other = "!11aa11c2", "!22bb22d5", "!33cc33e9", "!0000aac2"   # other shares r1's last byte
    for nid in (r1, r2, s2):
        db.upsert_node(nid, last_seen=1.0)
        db.set_node_flags(nid, is_mine=True)
    db.upsert_node(other, last_seen=1.0)
    now = _t.time()

    def pkt(pid, relay, hop_start=3, hop_limit=2, mqtt=False):
        return {"id": pid, "from": 0x22BB22D5, "fromId": r2, "to": 0xFFFFFFFF, "toId": "^all", "rxTime": now,
                "hopStart": hop_start, "hopLimit": hop_limit, "relayNode": relay, "viaMqtt": mqtt, "rxSnr": 5.0,
                "decoded": {"portnum": "TELEMETRY_APP", "telemetry": {}}}
    proc.handle(pkt(1, 0xC2))                     # 1 hop, relayed by ...c2: two nodes match, r1 is mine -> r1
    proc.handle(pkt(2, 0xC2))
    proc.handle(pkt(3, 0xC2, mqtt=True))          # MQTT: ignored
    proc.handle(pkt(4, 0xE9, hop_limit=1))        # 2 hops: relay heard someone else, not necessarily r2
    assert db.one("SELECT relay_node FROM packets WHERE from_id=? LIMIT 1", (r2,))["relay_node"] == 0xC2
    assert db.one("SELECT time FROM links WHERE from_id=? AND to_id=? AND source='relay'", (r2, r1))
    assert not db.one("SELECT 1 FROM links WHERE source='relay' AND to_id=?", (s2,))
    # r1's own NeighborInfo: it hears r2 at -12.5 dB
    proc.handle({"id": 5, "from": 0x11AA11C2, "fromId": r1, "to": 0xFFFFFFFF, "toId": "^all", "rxTime": now,
                 "hopStart": 3, "hopLimit": 3, "decoded": {"portnum": "NEIGHBORINFO_APP", "neighborinfo": {
                     "nodeId": 0x11AA11C2, "neighbors": [{"nodeId": 0x22BB22D5, "snr": -12.5}]}}})
    lt, _ = _tester(stack)
    l = next(x for x in lt.mesh_links() if (x["a"], x["b"]) == (r1, r2))
    assert l["a_to_b"] is None and l["b_to_a"] is None and l["down_since"] is None   # no traceroute over it
    heard = l["heard"]["b_to_a"]                                                     # r2 -> r1, heard by r1
    assert heard["relay"]["count_24h"] == 2 and heard["neighborinfo"]["snr"] == -12.5
    assert l["heard"]["a_to_b"] == {}
    assert db.node_by_last_byte(0xC2) is None and db.node_by_last_byte(0xD5) == r2   # ambiguous without "among"


def test_restart_abandons_pending_probes_without_counting_them(stack):
    from loraread.health import LinkTester
    lt, radio = _tester(stack)
    lt.probe("!bbbb0002")
    lt.on_routing(radio.iface._id, "!bbbb0002", None)          # ok
    lt.probe("!bbbb0002")                                       # still pending when LoRaRead stops
    LinkTester(stack["db"], stack["settings"], stack["bus"], radio, clock=stack["clock"])  # restart
    s = lt.summary()["!bbbb0002"]
    assert lt.list("!bbbb0002")[0]["status"] == "abandoned"
    assert s["last_done"]["status"] == "ok" and s["last"]["status"] == "ok" and (s["ok"], s["total"]) == (1, 1)


# ---------------------------------------------------------------- LLM console (llm_calls log)
def _fake_ollama(reply_text):
    """reply_text: one reply, or a list of replies given in turn (the last one repeats)."""
    replies = list(reply_text) if isinstance(reply_text, (list, tuple)) else [reply_text]
    """Tiny stand-in for Ollama on a free port: /api/tags + /api/chat."""
    import http.server
    import json as _json
    import threading as _th

    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, obj):
            b = _json.dumps(obj).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

        def do_GET(self):
            self._send({"models": [{"name": "llama3.2:1b"}]})

        def do_POST(self):
            seen.append(_json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            content = replies[min(len(seen) - 1, len(replies) - 1)]
            self._send({"message": {"role": "assistant", "content": content}, "done_reason": "stop",
                        "total_duration": 1_500_000_000, "load_duration": 100_000_000,
                        "prompt_eval_count": 42, "eval_count": 17})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    _th.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def test_llm_console_logs_request_response_and_outcome(stack):
    srv, seen = _fake_ollama("Loud and clear! " + "x" * 300)
    try:
        stack["settings"].set("ollama_host", f"http://127.0.0.1:{srv.server_address[1]}")
        stack["settings"].set("ollama_model", "llama3.2")
        stack["modes"].set_auto_mode("llm")
        stack["disp"].llm_log.bus = stack["bus"]                     # the test dispatcher has no bus by default
        stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "read me?", 40))
    finally:
        srv.shutdown()
    assert stack["sender"].sent[0]["source"] == "llm"
    c = stack["disp"].llm_log.list()[-1]
    assert c["kind"] == "dm" and c["peer_id"] == "!bbbb0002" and c["prompt"] == "read me?" and c["msg_id"]
    assert c["status"] == "ok" and c["model"] == "llama3.2:1b" and c["http_status"] == 200
    assert c["request"]["messages"][0]["role"] == "system" and c["request"]["messages"][-1]["content"] == "read me?"
    assert seen[0]["messages"] == c["request"]["messages"]               # logged exactly what was sent
    assert c["response"].startswith("Loud and clear!") and c["stats"]["trimmed"] and c["stats"]["reply_tokens"] == 17
    assert c["outcome"] == "sent" and c["sent_text"] == stack["sender"].sent[0]["text"] and len(c["sent_text"].encode()) <= 200
    assert any(e["type"] == "llm_call" and e["data"]["status"] == "ok" for e in stack["bus"].events)


def test_llm_console_logs_failure_and_canned_fallback(stack):
    stack["settings"].set("ollama_host", "http://127.0.0.1:1")
    stack["settings"].set("ollama_timeout_s", 1)
    stack["modes"].set_auto_mode("llm")
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "hey", 41))
    c = stack["disp"].llm_log.list()[-1]
    assert c["status"] == "error" and "not reachable" in c["error"]
    assert c["outcome"] == "canned_fallback" and c["sent_text"] == stack["sender"].sent[0]["text"]


# ---------------------------------------------------------------- network health for ★ nodes (commands + LLM context)
def _netstatus_stack(stack):
    """Stack with a NetworkStatus wired in: base !aaaa0001, my nodes RLY1 (direct) and RLY2 (via RLY1)."""
    from loraread.netstatus import NetworkStatus
    db = stack["db"]
    lt, radio = _tester(stack)
    radio.status = lambda: {"state": "connected", "my_id": MY_ID, "long_name": "Base_Test", "short_name": "BASE",
                            "modem_preset": "LONG_FAST", "region": "US", "last_rx": __import__("time").time()}
    db.upsert_node(MY_ID, is_self=1, short_name="BASE", long_name="Base_Test")
    for nid, ln, sn, hops in (("!bbbb0002", "Relay_r1", "RLY1", 0), ("!dddd0004", "Relay_r2", "RLY2", 1)):
        db.upsert_node(nid, long_name=ln, short_name=sn, hops_away=hops, last_seen=__import__("time").time(), battery=80)
        db.set_node_flags(nid, is_mine=True)
    db.upsert_node("!eeee0005", long_name="Stranger", short_name="STR", last_seen=1.0)
    ns = NetworkStatus(db, radio, lt, stack["settings"])
    stack["disp"].netstatus = ns
    # r1 answers a ping; r2's traceroute measured r1<->r2 at -13.75 / -17.75 dB
    lt.probe("!bbbb0002"); lt.on_routing(radio.iface._id, "!bbbb0002", None, {"snr": 6.0, "rssi": -90, "hops": 0})
    stack["proc"].on_traceroute = lt.on_traceroute
    lt.probe("!dddd0004", kind="traceroute")
    stack["proc"].handle({"from": 0xDDDD0004, "fromId": "!dddd0004", "to": int(MY_ID[1:], 16), "toId": MY_ID, "id": 77,
                          "decoded": {"portnum": "TRACEROUTE_APP", "requestId": radio.iface._id, "traceroute": {
                              "route": [0xBBBB0002], "snrTowards": [24, -55], "routeBack": [0xBBBB0002], "snrBack": [-71, 26]}}})
    return ns


def test_status_commands_only_for_my_nodes(stack):
    ns = _netstatus_stack(stack)
    sent = stack["sender"].sent
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "status", 501))
    r = sent[-1]["text"]
    assert sent[-1]["source"] == "cmd" and sent[-1]["dest"] == "!bbbb0002"
    assert r.startswith("BASE ok.") and "RLY1 5/5" in r and "RLY2 1/5" in r and len(r.encode()) <= 200
    stack["clock"].t += 10
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "r2?", 502))
    r = sent[-1]["text"]
    assert r.startswith("RLY2: 1/5") and "RLY2>RLY1 -17.8dB" in r and "batt 80%" in r
    stack["clock"].t += 10
    stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "/links", 503))
    assert "RLY1-RLY2 1/5 -13.8/-17.8dB" in sent[-1]["text"]
    # a stranger asking the same gets a normal (canned) reply - no network data
    stack["proc"].handle(text_packet("!eeee0005", MY_ID, "status", 504))
    assert sent[-1]["dest"] == "!eeee0005" and sent[-1]["source"] == "auto" and "RLY" not in sent[-1]["text"]
    # ordinary questions from my nodes are not commands
    assert ns.command_reply("how are you?") is None and ns.command_reply("Is it raining?") is None
    assert ns.command_reply("help").startswith("Cmds") and "Unknown node" in ns.command_reply("status zz9")
    # commands show up in the LLM console
    assert [c["kind"] for c in stack["disp"].llm_log.list()].count("command") == 3


def test_llm_gets_live_status_only_for_my_nodes(stack):
    _netstatus_stack(stack)
    srv, seen = _fake_ollama("All good out there.")
    try:
        stack["settings"].set("ollama_host", f"http://127.0.0.1:{srv.server_address[1]}")
        stack["modes"].set_auto_mode("llm")
        stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "how is r2 doing?", 601))
        stack["proc"].handle(text_packet("!eeee0005", MY_ID, "how is r2 doing?", 602))
    finally:
        srv.shutdown()
    mine_sys, other_sys = seen[0]["messages"][0]["content"], seen[1]["messages"][0]["content"]
    assert "NETWORK STATUS" in mine_sys and "RLY2 (Relay_r2): REACHABLE, signal 1/5 very weak (weak link RLY2->RLY1 -18 dB)" in mine_sys
    assert "The question is about: RLY2 (Relay_r2)." in mine_sys and "battery 80%" in mine_sys
    assert "RLY1 (Relay_r1):" not in mine_sys                                  # focused on the node asked about
    assert "Answer network questions only from these lines" in mine_sys
    assert "Summary: 2 of 2 of my nodes reachable. All checked nodes are reachable. Weak signal: RLY2." in mine_sys
    assert "NETWORK STATUS" not in other_sys and "RLY" not in other_sys          # stranger: no data


def test_status_block_only_for_network_questions(stack):
    ns = _netstatus_stack(stack)
    assert ns.is_network_question("how is r2 doing?") and ns.is_network_question("battery on RLY1?")
    assert ns.is_network_question("is the mesh up") and ns.is_network_question("Relay_r1 there?")
    assert not ns.is_network_question("what's your favorite color?")
    assert not ns.is_network_question("Do you like plushies?")
    # a DM naming a node gets only that node's line (the 1B model confused nodes when all were listed)
    b = ns.llm_block("how is r2 doing?")
    assert "The question is about: RLY2 (Relay_r2)." in b and "RLY2 (Relay_r2): REACHABLE" in b
    assert "RLY1 (Relay_r1):" not in b and "Summary: 2 of 2" in b
    assert "RLY1 (Relay_r1):" in ns.llm_block("is the mesh ok?") and "RLY2 (Relay_r2):" in ns.llm_block("network?")


# ---------------------------------------------------------------- LLM repetition fixes (history age, prompt, retry)
def test_default_system_prompt_keeps_safety_and_allows_opinions():
    from loraread.db import Settings
    p = Settings.DEFAULTS["ollama_system_prompt"]
    assert "appropriate for minors" in p and "Do not allow inappropriate comments or content" in p
    assert "playful opinions" in p and "Never answer only that you are a bot" in p and "180 characters" in p
    assert Settings.DEFAULTS["ollama_history"] == 8 and Settings.DEFAULTS["ollama_history_max_age_min"] == 30


def test_history_leaves_out_stale_messages(stack):
    import time as _t
    db, disp = stack["db"], stack["disp"]
    old = _t.time() - 3600
    db.insert_message(packet_id=1, rx_time=old, direction="in", from_id="!bbbb0002", to_id=MY_ID, is_dm=1, text="bye")
    db.insert_message(packet_id=None, rx_time=old + 1, direction="out", from_id=MY_ID, to_id="!bbbb0002", is_dm=1,
                      text="goodbye", status="acked", source="llm")
    mid = db.insert_message(packet_id=2, rx_time=_t.time(), direction="in", from_id="!bbbb0002", to_id=MY_ID,
                            is_dm=1, text="do you like cats?")
    msg = db.get_message(mid)
    assert [h["text"] for h in disp._context(msg, MY_ID).history] == ["do you like cats?"]
    stack["settings"].set("ollama_history_max_age_min", 0)              # 0 = no age limit
    assert [h["text"] for h in disp._context(msg, MY_ID).history] == ["bye", "goodbye", "do you like cats?"]


def test_repeated_reply_is_asked_again_without_history(stack):
    import time as _t
    db = stack["db"]
    db.insert_message(packet_id=None, rx_time=_t.time() - 60, direction="out", from_id=MY_ID, to_id="!bbbb0002",
                      is_dm=1, text="i am a bot", status="acked", source="llm")
    srv, seen = _fake_ollama(["I'm a bot.", "Cats are great - I'd pick a fluffy orange one!"])
    try:
        stack["settings"].set("ollama_host", f"http://127.0.0.1:{srv.server_address[1]}")
        stack["modes"].set_auto_mode("llm")
        stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "Do you like cats", 700))
    finally:
        srv.shutdown()
    assert stack["sender"].sent[-1]["text"] == "Cats are great - I'd pick a fluffy orange one!"
    assert len(seen) == 2 and len(seen[0]["messages"]) > 2 and len(seen[1]["messages"]) == 2   # retry: no history
    c = stack["disp"].llm_log.list()[-1]
    assert c["stats"]["retry"]["first_reply"] == "I'm a bot." and c["stats"]["retry"]["repeated"] == "i am a bot"
    # a fresh, different reply is not retried
    from loraread.responders.ollama import OllamaResponder
    r = OllamaResponder(stack["settings"].get)
    assert r.repeats_recent("Cats are great!", [{"direction": "out", "text": "i am a bot"}]) is None
    assert r.repeats_recent("I'm a bot", [{"direction": "out", "text": "i am a bot"}]) == "i am a bot"


def test_history_drops_terse_and_bot_replies_and_adds_reminder(stack):
    from loraread.responders.base import ReplyContext
    from loraread.responders.ollama import REMINDER, OllamaResponder
    r = OllamaResponder(stack["settings"].get)
    hist = [{"direction": "in", "text": "what's your favorite game?"}, {"direction": "out", "text": "i'm a bot"},
            {"direction": "in", "text": "aww ok"}, {"direction": "out", "text": "me too"},
            {"direction": "in", "text": "do you like rain?"},
            {"direction": "out", "text": "Rain on my antenna sounds like applause to me!"},
            {"direction": "in", "text": "Blankets or pillows?"}]
    msgs = r._messages(ReplyContext(peer_id="!b", peer_name="B", text="Blankets or pillows?", history=hist))
    contents = [m["content"] for m in msgs]
    assert "i'm a bot" not in contents and "me too" not in contents                    # terse / bot replies dropped
    assert "Rain on my antenna sounds like applause to me!" in contents                 # real answers kept
    assert "what's your favorite game?" in contents and "aww ok" in contents            # user turns always kept
    assert msgs[-2] == {"role": "system", "content": REMINDER} and msgs[-1]["content"] == "Blankets or pillows?"
    assert contents.count("Blankets or pillows?") == 1
    # no history -> no reminder
    assert len(r._messages(ReplyContext(peer_id="!b", peer_name="B", text="hi", history=[]))) == 2
    assert r.is_deflection("I'm a bot, no opinions.") and r.is_deflection("i don't have preferences")
    assert not r.is_deflection("I'm a robot who loves cats and long walks on the mesh!")


def test_bot_deflection_is_asked_again(stack):
    srv, seen = _fake_ollama(["i don't have preferences", "Pillows! Stacked high like a relay tower."])
    try:
        stack["settings"].set("ollama_host", f"http://127.0.0.1:{srv.server_address[1]}")
        stack["modes"].set_auto_mode("llm")
        stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "Blankets or pillows?", 710))
    finally:
        srv.shutdown()
    assert stack["sender"].sent[-1]["text"] == "Pillows! Stacked high like a relay tower."
    assert stack["disp"].llm_log.list()[-1]["stats"]["retry"]["repeated"] == "(only said it's a bot)"


# ---------------------------------------------------------------- blocked topics (romance etc.)
def test_blocked_topic_matcher():
    from loraread.responders.topics import blocked_topic
    for bad in ("maybe she's practicing for her next doggy date?", "a sloppy romantic streak", "do you have a crush on anyone",
                "will you kiss me", "is he your boyfriend", "we went on a date", "are you dating anyone", "flirting is fun",
                "they fell in love", "her love life", "want to marry me", "send nudes"):
        assert blocked_topic(bad), bad
    for ok in ("I love cows", "animal lovers unite", "what's the date today?", "my software is out of date",
               "lovebirds are parrots", "naked mole rats are weird", "I love swimming", "up to date firmware",
               "Daisy licked me five times", "Sussex is in England", "cuddly penguins"):
        assert blocked_topic(ok) is None, ok


def test_romance_dm_gets_redirect_without_llm(stack):
    srv, seen = _fake_ollama("sure!")
    try:
        stack["settings"].set("ollama_host", f"http://127.0.0.1:{srv.server_address[1]}")
        stack["modes"].set_auto_mode("llm")
        stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "do you have a crush on anyone?", 800))
    finally:
        srv.shutdown()
    from loraread.responders.topics import REDIRECTS
    assert seen == [] and stack["sender"].sent[-1]["text"] in REDIRECTS     # Ollama never called
    assert stack["disp"].llm_log.list()[-1]["stats"]["blocked"] == {"where": "dm", "matched": "a crush"}


def test_romantic_llm_reply_is_retried_then_redirected(stack):
    from loraread.responders.topics import REDIRECTS, TOPIC_RULE
    srv, seen = _fake_ollama(["Daisy has a romantic streak, ready for a doggy date!", "Daisy sounds like a happy pup!"])
    try:
        stack["settings"].set("ollama_host", f"http://127.0.0.1:{srv.server_address[1]}")
        stack["modes"].set_auto_mode("llm")
        stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "she licks everyone 5 times", 801))
        assert stack["sender"].sent[-1]["text"] == "Daisy sounds like a happy pup!"
        assert TOPIC_RULE in seen[1]["messages"][0]["content"] and len(seen[1]["messages"]) == 2
        b = stack["disp"].llm_log.list()[-1]["stats"]["blocked"]
        assert b["where"] == "reply" and b["fixed_by"] == "retry" and b["matched"].lower() == "romantic"
    finally:
        srv.shutdown()
    srv, seen = _fake_ollama(["Let's go on a date!", "A kiss for Daisy!"])          # retry still romantic
    try:
        stack["settings"].set("ollama_host", f"http://127.0.0.1:{srv.server_address[1]}")
        stack["clock"].t += 10
        stack["proc"].handle(text_packet("!bbbb0002", MY_ID, "what should we do today", 802))
    finally:
        srv.shutdown()
    assert stack["sender"].sent[-1]["text"] in REDIRECTS
    assert stack["disp"].llm_log.list()[-1]["stats"]["blocked"]["fixed_by"] == "redirect"


def test_history_leaves_out_blocked_topics(stack):
    from loraread.responders.base import ReplyContext
    from loraread.responders.ollama import OllamaResponder
    r = OllamaResponder(stack["settings"].get)
    hist = [{"direction": "in", "text": "do you like dogs?"},
            {"direction": "out", "text": "Daisy has a sloppy romantic streak, maybe a doggy date next?"},
            {"direction": "in", "text": "she is so cute"}]
    contents = [m["content"] for m in r._messages(ReplyContext(peer_id="!b", peer_name="B", text="ok", history=hist))]
    assert not any("romantic" in c for c in contents) and "do you like dogs?" in contents


def test_default_prompt_has_romance_rule_and_safety():
    from loraread.db import Settings
    p = Settings.DEFAULTS["ollama_system_prompt"]
    assert "Never talk about romance, dating, crushes, flirting, kissing" in p and "appropriate for minors" in p


def test_persona_follows_the_users_topic_not_radio():
    from loraread.db import Settings
    from loraread.responders.ollama import REMINDER
    from loraread.responders.topics import REDIRECTS
    p = Settings.DEFAULTS["ollama_system_prompt"]
    assert "radio operator" not in p and "stay on their topic" in p and "only talk about radios or the mesh if they ask" in p
    assert "appropriate for minors" in p and "Never talk about romance" in p           # safety rules unchanged
    assert "reply to what the person just said" in REMINDER
    assert not any("radio" in r.lower() for r in REDIRECTS)


def test_demo_mode_seeds_a_simulated_mesh(tmp_path):
    """--demo: a connected fake radio, made-up nodes around UIC, link checks and LLM console rows; no real ports."""
    import copy

    from loraread.config import DEFAULTS
    from loraread.core import LoRaRead
    from loraread.demo import NODES, SELF_ID, seed

    cfg = copy.deepcopy(DEFAULTS)
    cfg.update(demo=True)
    cfg["storage"]["db_path"] = str(tmp_path / "demo.db")
    cfg["storage"]["meshcore_db_path"] = str(tmp_path / "demo-meshcore.db")
    cfg["storage"]["export_dir"] = str(tmp_path / "exports")
    core = LoRaRead(cfg)
    core.start()
    try:
        seed(core)
        st = core.radio.status()
        assert st["state"] == "connected" and st["my_id"] == SELF_ID and st["region"] == "US"
        assert core.db.one("SELECT COUNT(*) n FROM nodes")["n"] == len(NODES) + 1
        assert all(n["node_id"].startswith("!de30") for n in core.db.list_nodes())
        summary = core.probes.summary()
        mine = [n[0] for n in NODES if n[9] == "mine"]
        assert all(summary[nid]["last_done"]["status"] == "ok" for nid in mine)
        assert core.probes.mesh_links()
        assert core.db.one("SELECT COUNT(*) n FROM llm_calls")["n"] >= 8
        assert core.radio.demo_ports[0]["device"] == "DEMO"
    finally:
        core.stop()
