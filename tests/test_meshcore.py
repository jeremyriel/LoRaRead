"""MeshCore backend, firmware detection and the network swap, against the simulated radio (no hardware)."""
import copy
import json
import time

import pytest
from meshcore import EventType

from loraread.backends.detect import detect_firmware, is_meshcore_reply
from loraread.backends.meshcore import config as mcconfig
from loraread.backends.meshcore.processor import message_key, split_sender
from loraread.config import DEFAULTS
from loraread.core import LoRaRead, Stack
from loraread.demo_meshcore import KEYS, SELF_ID, DemoMeshCoreRadio
from loraread.events import EventBus


def wait_for(condition, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def nid(prefix: str) -> str:
    return KEYS[prefix][:12]


CHAT, REPEATER, ROOM = "d4de3100e5f6", "a1de3100a1b2", "f6de31005e6f"
RELAYED_REPEATER, SILENT_CHAT, PENDING = "c3de31001a2b", "e5de31003c4d", "5bde3100701a"


def make_cfg(tmp_path, **radio):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["demo"] = True
    cfg["storage"] = {"db_path": str(tmp_path / "mt.db"), "meshcore_db_path": str(tmp_path / "mc.db"),
                      "export_dir": str(tmp_path / "exports")}
    cfg["radio"].update(firmware="meshcore", send_interval_s=0, **radio)
    return cfg


@pytest.fixture
def mesh(tmp_path, monkeypatch):
    monkeypatch.setattr(DemoMeshCoreRadio, "chatter", False)
    bus = EventBus()
    events = []
    bus.subscribe(events.append)
    stack = Stack("meshcore", make_cfg(tmp_path), bus)
    stack.radio.fake.delay = 0.01
    stack.radio.start()      # not stack.start(): link checks are driven by hand here
    stack.events = events
    yield stack
    stack.stop()
    stack.db.close()


def dm(mesh, prefix, text, ts=1_700_000_000, **extra):
    mesh.radio.emit(EventType.CONTACT_MSG_RECV, {"pubkey_prefix": nid(prefix), "text": text, "sender_timestamp": ts,
                                                  "txt_type": 0, "path_len": 0, "SNR": 6.0, **extra})


def test_connect_reads_radio_and_turns_on_contact_approval(mesh):
    st = mesh.radio.status()
    assert st["state"] == "connected" and st["my_id"] == SELF_ID and st["network"] == "meshcore"
    assert st["modem_preset"] == "SF7" and st["contacts"]["max"] == 100 and st["max_text_bytes"] == 133
    assert mesh.radio.fake.self_info["manual_add_contacts"] is True
    assert mesh.db.get_node(nid(REPEATER))["kind"] == "repeater"
    assert mesh.db.get_node(nid(CHAT))["contact_state"] == "approved"
    assert [c["name"] for c in mesh.radio.channels] == ["Public", "#chicago"]


def test_dm_is_answered_once_and_acked(mesh):
    dm(mesh, CHAT, "hello base")
    dm(mesh, CHAT, "hello base")     # the sender's retry carries the same timestamp
    assert wait_for(lambda: mesh.radio.fake.sent)
    assert wait_for(lambda: mesh.db.one("SELECT 1 FROM messages WHERE direction='out' AND status='acked'"))
    assert len(mesh.radio.fake.sent) == 1 and mesh.radio.fake.sent[0][0] == KEYS[CHAT]
    assert mesh.db.one("SELECT COUNT(*) n FROM messages WHERE direction='in'")["n"] == 1


def test_rooms_repeaters_and_channels_are_never_auto_replied(mesh):
    dm(mesh, ROOM, "meetup saturday", txt_type=2, signature=KEYS[CHAT][:8])
    dm(mesh, REPEATER, "I am a repeater")
    dm(mesh, REPEATER, "ver 1.19", txt_type=1)     # console reply: not a message at all
    mesh.radio.emit(EventType.CHANNEL_MSG_RECV, {"channel_idx": 0, "text": "Alice: hi all", "sender_timestamp": 5,
                                                 "path_len": 1})
    time.sleep(0.3)
    assert mesh.radio.fake.sent == []
    rows = mesh.db.conversation_messages("all")
    assert [r["text"] for r in rows] == ["meetup saturday", "I am a repeater", "hi all"]
    assert rows[0]["sender_name"] == "West Loop T1000" and rows[0]["from_id"] == nid(ROOM)
    assert rows[2]["from_id"] is None and rows[2]["sender_name"] == "Alice" and rows[2]["channel"] == 0


def test_text_limit_and_unapproved_destination(mesh):
    with pytest.raises(ValueError, match="133"):
        mesh.radio.send_text("x" * 134, dest=nid(CHAT))
    mid = mesh.radio.send_text("hi", dest=nid(PENDING))
    assert wait_for(lambda: mesh.db.get_message(mid)["status"].startswith("failed"))
    assert mesh.radio.fake.sent == []


def test_contact_approval_and_removal(mesh):
    assert mesh.db.get_node(nid(PENDING)) is None
    from loraread.demo_meshcore import contact_record

    mesh.radio.emit(EventType.NEW_CONTACT, contact_record(PENDING))
    assert mesh.db.get_node(nid(PENDING))["contact_state"] == "pending"
    assert KEYS[PENDING] not in mesh.radio.fake.contacts     # nothing is added without the user
    mesh.radio.add_contact(mesh.radio.fake, nid(PENDING))
    assert KEYS[PENDING] in mesh.radio.fake.contacts
    assert mesh.db.get_node(nid(PENDING))["contact_state"] == "approved"
    mesh.radio.remove_contact(mesh.radio.fake, nid(PENDING))
    assert mesh.db.get_node(nid(PENDING))["contact_state"] == "pending"


def test_unreadable_dm_is_reported(mesh):
    payload = bytes([int(SELF_ID[:2], 16), 0x99]) + b"cipher"
    mesh.radio.emit(EventType.RX_LOG_DATA, {"payload_type": 2, "payload_typename": "TEXT_MSG", "path_len": 0,
                                            "pkt_payload": payload, "snr": 1.0, "rssi": -100})
    assert any(e["type"] == "unreadable_dm" for e in mesh.events)


def run_probe(mesh, prefix, kind):
    pid = mesh.probes.probe(nid(prefix), kind=kind)
    assert wait_for(lambda: mesh.db.one("SELECT status FROM probes WHERE id=?", (pid,))["status"] != "pending")
    return mesh.db.one("SELECT * FROM probes WHERE id=?", (pid,))


def test_chat_ping_uses_telemetry_then_path_discovery(mesh):
    assert run_probe(mesh, CHAT, "ping")["status"] == "ok"
    assert mesh.db.get_node(nid(CHAT))["temperature"] == 4.5
    assert run_probe(mesh, SILENT_CHAT, "ping")["status"] == "ok"      # telemetry refused, path discovery answers
    assert mesh.db.get_node(nid(SILENT_CHAT))["temperature"] is None
    assert mesh.radio.fake.sent == []                                  # nothing visible was sent


def test_dm_fallback_only_when_enabled_and_mine(mesh, monkeypatch):
    fake = mesh.radio.fake
    mesh.db.set_node_flags(nid(CHAT), is_mine=True)

    async def silent(*a, **k):
        return None

    monkeypatch.setattr(fake.commands, "req_telemetry_sync", silent)
    monkeypatch.setattr(fake.commands, "send_path_discovery_sync", silent)
    assert run_probe(mesh, CHAT, "ping")["status"] == "timeout" and fake.sent == []
    mesh.settings.set("ping_dm_fallback", True)
    assert run_probe(mesh, CHAT, "ping")["status"] == "ok" and len(fake.sent) == 1


def test_repeater_ping_reads_status_and_neighbours(mesh):
    mesh.db.set_secret(nid(REPEATER), "")
    r = run_probe(mesh, REPEATER, "ping")
    assert r["status"] == "ok" and r["snr"] is not None
    assert wait_for(lambda: mesh.db.one("SELECT 1 FROM links WHERE source='neighborinfo' AND to_id=?",
                                        (nid(REPEATER),)))
    assert mesh.db.get_node(nid(REPEATER))["voltage"] == 4.05


def test_trace_records_both_directions_and_weakest_hop(mesh):
    mesh.db.set_node_flags(nid(REPEATER), is_mine=True)
    mesh.db.set_node_flags(nid(RELAYED_REPEATER), is_mine=True)
    r = run_probe(mesh, RELAYED_REPEATER, "traceroute")
    assert r["status"] == "ok", r["error"]
    route = json.loads(r["route"])
    assert route["route"] == [SELF_ID, nid(REPEATER), nid(RELAYED_REPEATER)]
    assert route["route_back"] == [nid(RELAYED_REPEATER), nid(REPEATER), SELF_ID]
    assert r["snr"] == min(route["snr_towards"] + route["snr_back"]) and r["hops"] == 1
    assert mesh.probes.mesh_links()


def test_scheduled_kind_never_traces_chat_nodes(mesh):
    node = mesh.db.get_node(nid(CHAT))
    assert mesh.radio.probe_kind_for(node, "traceroute") == "ping"
    assert mesh.radio.probe_kind_for({"kind": "repeater", "hops_away": 1}, "auto") == "traceroute"
    assert run_probe(mesh, CHAT, "traceroute")["status"] == "failed:unsupported"


def test_nodes_that_are_not_contacts_are_not_checked(mesh):
    mesh.db.set_node_flags(nid(PENDING), is_mine=True)
    mesh.db.upsert_node(nid(PENDING), contact_state="pending")
    mesh.db.set_node_flags(nid(CHAT), is_mine=True)
    assert mesh.probes.run_all() == [nid(CHAT)]


def test_radio_settings_validate_and_apply(mesh):
    with pytest.raises(ValueError):
        mcconfig.apply(mesh.radio, {"tx_power": 40})
    with pytest.raises(ValueError):
        mcconfig.apply(mesh.radio, {"sf": 20})
    applied = mcconfig.apply(mesh.radio, {"name": "Base 2", "sf": 8, "tx_power": 20, "telemetry_base": 2})
    assert {a[0] for a in applied} == {"name", "radio", "tx_power", "telemetry_base"}
    assert mcconfig.summary(mesh.radio)["sf"] == 8
    with pytest.raises(ValueError):
        mcconfig.set_channel(mesh.radio, 2, "private", None)
    mcconfig.set_channel(mesh.radio, 2, "#test", None)
    assert mesh.radio.channels[-1]["name"] == "#test"


def test_helpers():
    assert split_sender("Bob: hi: there") == ("Bob", "hi: there")
    assert split_sender("no name here") == (None, "no name here")
    assert message_key(1, "a") == message_key(1, "a") != message_key(2, "a")


class FakeSerial:
    def __init__(self, answers):
        self.answers, self.out = answers, b""

    def write(self, data):
        for query_start, reply in self.answers.items():
            if data.startswith(query_start):
                self.out += reply

    def reset_input_buffer(self):
        self.out = b""

    def read(self, n):
        out, self.out = self.out[:n], self.out[n:]
        if not out:
            time.sleep(0.01)
        return out

    def close(self):
        pass


@pytest.mark.parametrize("answers, expected", [
    ({b"<": b"boot noise>\x50\x00\r\x0b" + bytes(78)}, "meshcore"),
    ({b"\x94\xc3": b"\x94\xc3\x00\x02ab"}, "meshtastic"),
    ({b"\rver": b"  -> v1.19.0 (Build: x)\r\n"}, "repeater"),
    ({}, None),
])
def test_detect_needs_a_positive_answer(answers, expected):
    assert detect_firmware("X", opener=lambda port: FakeSerial(answers), wait_s=0.1) == expected


def test_meshcore_reply_matcher_ignores_other_frames():
    assert not is_meshcore_reply(b">\x01\x00\x00")
    assert not is_meshcore_reply(b">\x04\x00\r\x0bxx")     # too short to be device info
    assert not is_meshcore_reply(b"-> ver")


def test_switching_network_keeps_separate_histories(tmp_path, monkeypatch):
    monkeypatch.setattr(DemoMeshCoreRadio, "chatter", False)
    cfg = make_cfg(tmp_path)
    cfg["radio"]["firmware"] = "meshtastic"
    core = LoRaRead(cfg)
    seen = []
    core.bus.subscribe(lambda e: e["type"] == "network" and seen.append(e["data"]["network"]))
    core.start()
    try:
        first_db = core.db
        core.db.upsert_node("!aaaa0001", long_name="meshtastic only")
        core.switch("meshcore")
        assert core.network == "meshcore" and core.db is not first_db and seen == ["meshcore"]
        assert core.db.get_node("!aaaa0001") is None and core.radio.state == "connected"
        core.switch("meshtastic")
        assert core.db.get_node("!aaaa0001")["long_name"] == "meshtastic only"
        assert (tmp_path / "last_network").read_text() == "meshtastic"
    finally:
        core.stop()


def test_meshcore_api(mesh, tmp_path):
    from fastapi.testclient import TestClient

    from loraread.web.app import create_app

    class Core:
        pass

    core = Core()
    core.db, core.bus, core.settings, core.modes = mesh.db, mesh.radio.bus, mesh.settings, mesh.modes
    core.radio, core.dispatcher, core.probes, core.export_dir = mesh.radio, mesh.dispatcher, mesh.probes, tmp_path
    core.home = lambda: (41.87, -87.65)
    with TestClient(create_app(core, ["127.0.0.1"], 39517)) as c:
        st = c.get("/api/status").json()
        assert st["network"] == "meshcore" and st["max_text_bytes"] == 133 and st["capabilities"]["repeaters"]
        assert c.get("/api/radio/config").status_code == 409          # Meshtastic routes stay away
        assert c.post(f"/api/nodes/{nid(REPEATER)}/password", json={"password": "secret"}).json()["has_password"]
        assert "secret" not in c.get(f"/api/nodes/{nid(REPEATER)}").text
        assert "contact_json" not in c.get("/api/nodes").text
        assert c.post("/api/meshcore/radio", json={"changes": {"sf": 8}}).status_code == 409   # manual mode first
        c.post("/api/mode", json={"manual": True})
        assert c.post("/api/meshcore/radio", json={"changes": {"sf": 8}}).json()["applied"]
        assert c.get("/api/meshcore/radio").json()["sf"] == 8
        r = c.post(f"/api/nodes/{nid(CHAT)}/contact", json={"action": "remove"})
        assert r.json()["contact_state"] == "pending"
        assert c.post("/api/request_position", json={"dest": nid(CHAT)}).status_code == 400


def test_demo_seeds_a_meshcore_mesh(tmp_path, monkeypatch):
    from loraread.demo_meshcore import seed

    monkeypatch.setattr(DemoMeshCoreRadio, "chatter", False)
    core = LoRaRead(make_cfg(tmp_path))
    core.start()
    try:
        seed(core)
        assert core.db.one("SELECT COUNT(*) n FROM nodes")["n"] >= 12
        assert core.db.one("SELECT COUNT(*) n FROM messages")["n"] >= 8
        assert core.probes.summary() and core.probes.mesh_links()
        assert core.netstatus.command_reply("status")
        assert len(core.netstatus.command_reply("status").encode()) <= 133
    finally:
        core.stop()


# ---- setting up a new repeater over USB -------------------------------------------------
def test_repeater_setup_writes_only_what_changed_and_reboots_for_radio():
    from loraread.backends.meshcore import repeater as rp

    ser = rp.FakeRepeaterSerial()
    console = rp.Console(ser)
    before = rp.read(console)
    assert before["freq"] == 915.0 and before["tx_power"] == 22 and before["name"] == "New Repeater"
    applied = rp.apply(console, {"name": "Attic", "tx_power": "20", "freq": "910.525", "bw": "62.5", "sf": "7",
                                 "cr": "5", "admin_password": "s3cret", "guest_password": "look", "set_clock": True})
    assert [a[0] for a in applied] == ["name", "tx_power", "admin_password", "guest_password", "clock", "radio"]
    assert ser.state["radio"] == "910.525,62.5,7,5" and ser.state["rebooted"] == 1
    assert ser.state["password"] == "s3cret" and ser.state["guest.password"] == "look"
    assert "s3cret" not in repr(applied) and "look" not in repr(applied)
    ser.state["rebooted"] = 0
    assert rp.apply(console, {"name": "Attic"}) == [] and ser.state["rebooted"] == 0


@pytest.mark.parametrize("changes", [
    {"name": "bad:name"}, {"name": "x" * 32}, {"tx_power": 30}, {"admin_password": "a\rreboot"},
    {"admin_password": "x" * 16}, {"admin_password": "same", "guest_password": "same"},
    {"freq": 2000, "bw": 62.5, "sf": 7, "cr": 5},
])
def test_repeater_setup_rejects_bad_input_before_writing(changes):
    from loraread.backends.meshcore import repeater as rp

    ser = rp.FakeRepeaterSerial()
    original = dict(ser.state)
    with pytest.raises(ValueError):
        rp.apply(rp.Console(ser), {"name": "ok", **changes})
    assert ser.state == original


def test_repeater_setup_refuses_other_roles_and_silence():
    from loraread.backends.meshcore import repeater as rp

    ser = rp.FakeRepeaterSerial()
    ser.state["role"] = "room_server"
    with pytest.raises(rp.RepeaterError, match="not a repeater"):
        rp.read(rp.Console(ser))
    with pytest.raises(rp.RepeaterError, match="no answer") as err:
        rp.Console(FakeSerial({}), timeout=0.05).command("password hunter2")
    assert "hunter2" not in str(err.value)


def test_repeater_api_needs_this_computer_a_free_port_and_manual_mode(mesh, tmp_path):
    from fastapi.testclient import TestClient

    from loraread.web.app import create_app

    class Core:
        pass

    core = Core()
    core.db, core.bus, core.settings, core.modes = mesh.db, mesh.radio.bus, mesh.settings, mesh.modes
    core.radio, core.dispatcher, core.probes, core.export_dir = mesh.radio, mesh.dispatcher, mesh.probes, tmp_path
    core.home = lambda: (41.87, -87.65)
    app = create_app(core, ["127.0.0.1"], 39517)
    with TestClient(app) as remote:
        assert remote.post("/api/repeater/read", json={"port": "DEMO"}).status_code == 403
    with TestClient(app, client=("127.0.0.1", 5000)) as c:
        assert c.post("/api/repeater/read", json={"port": "DEMO"}).status_code == 409      # base radio holds it
        c.post("/api/radio/release", json={"release": True})
        assert c.post("/api/repeater/read", json={"port": "/etc/passwd"}).status_code == 400
        assert c.post("/api/repeater/read", json={"port": "DEMO"}).json()["name"] == "New Repeater"
        body = {"port": "DEMO", "changes": {"name": "Attic", "admin_password": "s3cret"}}
        assert c.post("/api/repeater/apply", json=body).status_code == 409                 # manual mode first
        c.post("/api/mode", json={"manual": True})
        assert c.post("/api/repeater/apply", json=body).status_code == 200
        assert c.post("/api/repeater/read", json={"port": "DEMO"}).json()["name"] == "Attic"
        assert "s3cret" not in c.get("/api/radio/settings_log").text
