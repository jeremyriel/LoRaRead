"""Meshtastic and MeshCore running at the same time: port allocation, two stacks, per-request network routing,
shared settings, the shared LLM lock. Simulated radios only."""
import copy
import threading
import time

import pytest

from loraread.backends.ports import PortAllocator
from loraread.config import DEFAULTS
from loraread.core import LoRaRead
from loraread.demo import DemoRadio
from loraread.demo_meshcore import DemoMeshCoreRadio


def wait_for(condition, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def cfg_for(tmp_path, **radio):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["storage"] = {"db_path": str(tmp_path / "mt.db"), "meshcore_db_path": str(tmp_path / "mc.db"),
                      "export_dir": str(tmp_path / "exports")}
    cfg["radio"].update(send_interval_s=0, **radio)
    return cfg


# ------------------------------------------------------------------ port allocation
class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def allocator(tmp_path, boards: dict, clock=None, **radio):
    """boards: port -> what it answers (or an Exception to raise). Returns (allocator, list of asked ports)."""
    asked = []

    def detect(port):
        asked.append(port)
        what = boards[port]
        if isinstance(what, Exception):
            raise what
        return what

    def lister():
        return [{"device": p, "likely_meshtastic": True} for p in boards]

    return PortAllocator(cfg_for(tmp_path, **radio), detect=detect, lister=lister, clock=clock or FakeClock()), asked


def test_two_cp210x_boards_go_to_their_own_networks(tmp_path):
    ports, asked = allocator(tmp_path, {"COM4": "meshtastic", "COM5": "meshcore"})
    assert ports.claim("meshcore") == "COM5"
    assert ports.claim("meshtastic") == "COM4"
    assert asked == ["COM4", "COM5"]              # COM4 was asked once, by the MeshCore radio, and remembered
    assert ports.claim("meshtastic") == "COM4" and len(asked) == 2
    assert ports.status()["owner"] == {"COM4": "meshtastic", "COM5": "meshcore"}


def test_repeater_port_is_listed_never_claimed(tmp_path):
    clock = FakeClock()
    ports, asked = allocator(tmp_path, {"COM6": "repeater"}, clock)
    assert ports.claim("meshcore") is None and ports.claim("meshtastic") is None
    assert ports.repeater_ports() == ["COM6"] and asked == ["COM6"]     # not asked again straight away
    assert "repeater" in ports.hint("meshcore")
    clock.t += 61
    ports.claim("meshcore")
    assert asked == ["COM6", "COM6"]


def test_silent_or_busy_port_is_asked_less_and_less(tmp_path):
    clock = FakeClock()
    ports, asked = allocator(tmp_path, {"COM3": None, "COM7": PermissionError("busy")}, clock)
    ports.claim("meshcore")
    assert asked == ["COM3", "COM7"]
    clock.t += 21
    ports.claim("meshcore")
    assert len(asked) == 4
    clock.t += 21                                  # the second wait is 40 s
    ports.claim("meshcore")
    assert len(asked) == 4
    clock.t += 20
    ports.claim("meshcore")
    assert len(asked) == 6


def test_released_port_is_asked_again(tmp_path):
    boards = {"COM4": "meshtastic"}
    ports, asked = allocator(tmp_path, boards)
    assert ports.claim("meshtastic") == "COM4"
    boards["COM4"] = "meshcore"                    # reflashed while unplugged
    ports.release("COM4", "meshtastic")
    assert ports.claim("meshtastic") is None
    assert ports.claim("meshcore") == "COM4"


def test_flashing_pause_asks_no_port(tmp_path):
    ports, asked = allocator(tmp_path, {"COM4": None})
    ports.pause(True)
    assert ports.claim("meshcore") is None and asked == []
    ports.pause(False)
    ports.claim("meshcore")
    assert asked == ["COM4"]


def test_fixed_ports_win_and_are_never_asked(tmp_path):
    ports, asked = allocator(tmp_path, {"COM4": "meshtastic", "COM9": "meshcore"}, meshcore_port="COM9")
    assert ports.claim("meshcore") == "COM9"
    assert ports.claim("meshtastic") == "COM4" and asked == ["COM4"]


def test_legacy_single_port_config(tmp_path):
    ports, _ = allocator(tmp_path, {"COM4": "meshtastic"}, port="COM4", firmware="meshtastic")
    assert ports.fixed == {"meshtastic": "COM4"}
    ports, asked = allocator(tmp_path, {"COM4": "meshcore", "COM5": "meshtastic"}, port="COM4")
    assert ports.claim("meshtastic") is None and asked == ["COM4"]   # only the configured port is considered


def test_repeater_setup_holds_ports(tmp_path):
    ports, asked = allocator(tmp_path, {"COM4": "meshtastic", "COM6": "repeater"})
    assert ports.claim("meshtastic") == "COM4"
    with pytest.raises(RuntimeError):
        with ports.hold("COM4"):
            pass
    done = []
    with ports.hold("COM6"):
        t = threading.Thread(target=lambda: done.append(ports.claim("meshcore")))
        t.start()
        t.join(0.2)
        assert t.is_alive()                        # the MeshCore radio waits instead of poking the repeater
    t.join(2)
    assert done == [None]


# ------------------------------------------------------------------ two stacks at once
@pytest.fixture
def both(tmp_path, monkeypatch):
    monkeypatch.setattr(DemoMeshCoreRadio, "chatter", False)
    monkeypatch.setattr(DemoRadio, "chatter", False, raising=False)
    cfg = cfg_for(tmp_path)
    cfg["demo"] = True
    core = LoRaRead(cfg)
    core.start()
    for st in core.stacks.values():
        if hasattr(st.radio, "fake"):
            st.radio.fake.delay = 0.01
    yield core
    core.stop()


def test_both_networks_run_with_separate_histories(both):
    mt, mc = both.stacks["meshtastic"], both.stacks["meshcore"]
    assert wait_for(lambda: mt.radio.state == "connected" and mc.radio.state == "connected")
    assert mt.db is not mc.db
    mt.db.upsert_node("!aaaa0001", long_name="meshtastic only")
    assert mc.db.get_node("!aaaa0001") is None
    assert both.db is mt.db and both.network == "meshtastic"       # the default for older callers


def test_events_carry_their_network(both):
    seen = []
    both.bus.subscribe(seen.append)
    both.stacks["meshcore"].modes.enter_manual()
    both.stacks["meshtastic"].modes.set_auto_mode("off")
    nets = [(e["type"], e.get("net")) for e in seen if e["type"] == "mode"]
    assert nets == [("mode", "meshcore"), ("mode", "meshtastic")]


def test_manual_mode_is_per_network(both):
    both.stacks["meshcore"].modes.enter_manual()
    assert both.stacks["meshcore"].modes.manual and not both.stacks["meshtastic"].modes.manual


def test_shared_and_per_network_settings(both):
    mt, mc = both.stacks["meshtastic"].settings, both.stacks["meshcore"].settings
    mc.set("home_lat", 41.5)
    mc.set("ollama_model", "llama3.2:1b")
    assert mt.get("home_lat") == 41.5 and mt.get("ollama_model") == "llama3.2:1b"
    mc.set("reply_filter", "mine")
    mc.set("ollama_system_prompt", "You are the MeshCore bot.")
    assert mt.get("reply_filter") == "all" and "MeshCore bot" not in mt.get("ollama_system_prompt")
    assert mc.all()["home_lat"] == 41.5


def test_api_routes_by_network(both):
    from fastapi.testclient import TestClient

    from loraread.web.app import create_app

    mt, mc = both.stacks["meshtastic"], both.stacks["meshcore"]
    mt.db.upsert_node("!aaaa0001", long_name="MT node", last_seen=time.time())
    with TestClient(create_app(both, ["127.0.0.1"], 39517)) as c:
        st = c.get("/api/status").json()
        assert set(st["networks"]) == {"meshtastic", "meshcore"} and st["network"] == "meshtastic"
        assert c.get("/api/status", headers={"X-LoRaRead-Net": "meshcore"}).json()["network"] == "meshcore"
        assert c.get("/api/status?net=meshcore").json()["network"] == "meshcore"
        assert c.get("/api/status?net=nope").status_code == 404
        mt_ids = {n["node_id"] for n in c.get("/api/nodes").json()}
        mc_ids = {n["node_id"] for n in c.get("/api/nodes", headers={"X-LoRaRead-Net": "meshcore"}).json()}
        assert "!aaaa0001" in mt_ids and "!aaaa0001" not in mc_ids
        c.post("/api/mode", json={"manual": True}, headers={"X-LoRaRead-Net": "meshcore"})
        assert mc.modes.manual and not mt.modes.manual
        c.post("/api/settings", json={"reply_filter": "mine"}, headers={"X-LoRaRead-Net": "meshcore"})
        assert mc.settings.get("reply_filter") == "mine" and mt.settings.get("reply_filter") == "all"
        assert c.get("/api/radio/config", headers={"X-LoRaRead-Net": "meshcore"}).status_code == 409
        ov = c.get("/api/overview").json()
        assert set(ov["networks"]) == {"meshtastic", "meshcore"}
        assert all(m["net"] in ("meshtastic", "meshcore") for m in ov["messages"])


def test_only_one_network_configured(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from loraread.web.app import create_app

    monkeypatch.setattr(DemoMeshCoreRadio, "chatter", False)
    cfg = cfg_for(tmp_path, networks=["meshcore"])
    cfg["demo"] = True
    core = LoRaRead(cfg)
    assert list(core.stacks) == ["meshcore"]
    core.stacks["meshcore"].settings.set("home_lat", 40.0)            # still kept in the shared place
    with TestClient(create_app(core, ["127.0.0.1"], 39517)) as c:
        r = c.get("/api/nodes", headers={"X-LoRaRead-Net": "meshtastic"})
        assert r.status_code == 404 and "turned off" in r.json()["error"]
    core.stop()


def test_llm_calls_take_turns(monkeypatch):
    from loraread.responders import ollama

    inside, most = [0], [0]

    class Resp:
        status = 200

        def __enter__(self):
            inside[0] += 1
            most[0] = max(most[0], inside[0])
            time.sleep(0.05)
            return self

        def __exit__(self, *a):
            inside[0] -= 1

        def read(self):
            return b'{"message": {"content": "hi"}}'

    monkeypatch.setattr(ollama.urllib.request, "urlopen", lambda *a, **k: Resp())
    r = ollama.OllamaResponder(lambda k: {"ollama_host": "http://x", "ollama_timeout_s": 5}.get(k))
    threads = [threading.Thread(target=r._chat, args=("m", [], {})) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert most[0] == 1


# ------------------------------------------------------------------ remote admin of a repeater (over the air)
REPEATER = "a1de3100a1b2"        # "Pilsen Rptr" in the simulated MeshCore mesh, a contact
MC = {"X-LoRaRead-Net": "meshcore"}


@pytest.fixture
def admin_client(both, caplog):
    from fastapi.testclient import TestClient

    from loraread.web.app import create_app

    mc = both.stacks["meshcore"]
    assert wait_for(lambda: mc.radio.state == "connected")
    assert wait_for(lambda: (mc.db.get_node(REPEATER) or {}).get("contact_state") == "approved")
    with TestClient(create_app(both, ["127.0.0.1"], 39517)) as c:
        yield c, mc


def test_remote_admin_reads_and_changes_settings(admin_client):
    c, mc = admin_client
    url = f"/api/meshcore/repeaters/{REPEATER}"
    assert c.get(url + "/settings", headers=MC).status_code == 400          # no admin password saved yet
    c.post(f"/api/nodes/{REPEATER}/password", json={"password": "wrong"}, headers=MC)
    r = c.get(url + "/settings", headers=MC)
    assert r.status_code == 400 and "login" in r.json()["error"]
    c.post(f"/api/nodes/{REPEATER}/password", json={"password": "attic"}, headers=MC)
    s = c.get(url + "/settings", headers=MC).json()
    assert s["name"] == "Pilsen Rptr" and s["sf"] == 7 and s["tx_power"] == 22 and "password" not in str(s)
    assert c.get(url + "/settings").status_code == 409                       # it's a MeshCore thing
    # writes need manual mode
    assert c.post(url + "/settings", json={"changes": {"tx_power": 17}}, headers=MC).status_code == 409
    assert c.post(url + "/reboot", headers=MC).status_code == 409
    c.post("/api/mode", json={"manual": True}, headers=MC)
    r = c.post(url + "/settings", json={"changes": {"tx_power": 17, "name": "Attic Rptr", "advert_interval": 120,
                                                    "admin_password": "sneaky"}}, headers=MC).json()
    assert {a["field"] for a in r["applied"]} == {"tx_power", "name", "advert_interval"}
    assert r["settings"]["tx_power"] == 17 and r["settings"]["name"] == "Attic Rptr" and not r["rebooting"]
    console = mc.radio.iface.mc.consoles[mc.radio._contact(REPEATER)["public_key"]]
    assert console.state["password"] == "attic"                              # passwords only via /password
    assert c.post(url + "/clock", headers=MC).json()["ok"]
    assert c.post(url + "/advert", headers=MC).json()["ok"]
    assert c.post(url + "/reboot", headers=MC).json()["reply"] == "rebooting"
    assert wait_for(lambda: console.state["rebooted"] == 1)
    r = c.post(url + "/settings", json={"changes": {"freq": 910.525, "bw": 250, "sf": 10, "cr": 5}}, headers=MC)
    assert r.json()["rebooting"] and console.state["radio"].startswith("910.525,250,10")


def test_remote_password_change_is_careful_and_never_shown(admin_client, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    c, mc = admin_client
    url = f"/api/meshcore/repeaters/{REPEATER}/password"
    c.post(f"/api/nodes/{REPEATER}/password", json={"password": "attic"}, headers=MC)
    c.post("/api/mode", json={"manual": True}, headers=MC)
    new = "Kx7-loft-9q"
    base = {"which": "admin", "password": new, "confirm": new}
    assert c.post(url, json=base, headers=MC).status_code == 400                       # not confirmed
    assert c.post(url, json={**base, "confirm": "x", "understood": True}, headers=MC).status_code == 400
    assert c.post(url, json={**base, "password": " a", "confirm": " a", "understood": True},
                  headers=MC).status_code == 400
    seen = []
    both_bus = mc.bus.bus
    both_bus.subscribe(seen.append)
    r = c.post(url, json={**base, "understood": True}, headers=MC)
    assert r.json() == {"ok": True, "verified": True}
    console = mc.radio.iface.mc.consoles[mc.radio._contact(REPEATER)["public_key"]]
    assert console.state["password"] == new and mc.db.get_secret(REPEATER) == new
    assert c.get(f"/api/meshcore/repeaters/{REPEATER}/settings", headers=MC).status_code == 200   # still logs in
    r = c.post(url, json={"which": "guest", "password": new, "confirm": new, "understood": True}, headers=MC)
    assert r.status_code == 400                                                         # guest must differ
    assert c.post(url, json={"which": "guest", "password": "hello", "confirm": "hello", "understood": True},
                  headers=MC).json()["ok"]
    assert console.state["guest.password"] == "hello"
    log_text = caplog.text + str(seen) + str(c.get("/api/radio/settings_log", headers=MC).json())
    assert new not in log_text and "hello" not in log_text
    assert new not in c.get(f"/api/nodes/{REPEATER}", headers=MC).text


def test_cli_replies_are_not_conversation(admin_client):
    c, mc = admin_client
    c.post(f"/api/nodes/{REPEATER}/password", json={"password": "attic"}, headers=MC)
    before = mc.db.one("SELECT COUNT(*) n FROM messages")["n"]
    c.get(f"/api/meshcore/repeaters/{REPEATER}/settings", headers=MC)
    assert mc.db.one("SELECT COUNT(*) n FROM messages")["n"] == before


def test_renames_show_everywhere_at_once(admin_client):
    c, mc = admin_client
    seen = []
    mc.bus.bus.subscribe(seen.append)
    url = f"/api/meshcore/repeaters/{REPEATER}"
    c.post(f"/api/nodes/{REPEATER}/password", json={"password": "attic"}, headers=MC)
    c.post("/api/mode", json={"manual": True}, headers=MC)
    c.post(url + "/settings", json={"changes": {"name": "Attic Rptr"}}, headers=MC)
    assert mc.db.get_node(REPEATER)["long_name"] == "Attic Rptr"
    assert any(e["type"] == "node" and e["data"]["node_id"] == REPEATER and e["data"]["long_name"] == "Attic Rptr"
               for e in seen)
    console = mc.radio.iface.mc.consoles[mc.radio._contact(REPEATER)["public_key"]]
    assert console.state["name"] == "Attic Rptr"
    c.post("/api/meshcore/radio", json={"changes": {"name": "Base MC"}}, headers=MC)    # this radio's own name
    assert mc.db.get_node(mc.radio.my_id)["long_name"] == "Base MC"
    assert any(e["type"] == "node" and e["data"]["node_id"] == mc.radio.my_id for e in seen)
