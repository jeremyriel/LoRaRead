"""MeshCore node discovery: nearby (discover request), announce, and the walk through repeaters' neighbour lists."""
import pytest

from loraread.backends.meshcore import discover as dsc
from loraread.demo_meshcore import DEMO_ADMIN_PASSWORD, KEYS

from tests.test_meshcore import nid, wait_for
from tests.test_meshcore import mesh  # noqa: F401  (the fixture)

HALSTED, BRONZEVILLE, HYDE_PARK = "8ede3100701d", "9fde3100701e", "a0de3100701f"
PILSEN, LOOP, STREETERVILLE = "a1de3100a1b2", "b2de3100c3d4", "4ade31007019"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(dsc, "LISTEN_S", 0.4)
    monkeypatch.setattr(dsc, "REMOTE_SCAN_WAIT_S", 0.05)
    monkeypatch.setattr(dsc, "COOLDOWN_S", 0)


def run(mesh, **opts):
    mesh.radio.discovery.start(**opts)
    assert wait_for(lambda: not mesh.radio.discovery.status()["running"], 10)
    st = mesh.radio.discovery.status()
    assert st["error"] is None, st["error"]
    return st


def found(st):
    return {f["node_id"]: f for f in st["found"]}


def test_nearby_finds_repeaters_and_sensors_in_range_only(mesh):
    assert wait_for(lambda: mesh.radio.state == "connected")
    st = run(mesh, depth=1)
    f = found(st)
    assert set(f) == {nid(PILSEN), nid(LOOP), nid(HALSTED)}          # no chat nodes or rooms: they never answer
    assert f[nid(HALSTED)]["new"] and f[nid(HALSTED)]["how"] == "answered" and f[nid(HALSTED)]["snr_in"] is not None
    node = mesh.db.get_node(nid(HALSTED))
    assert node["pubkey"] == KEYS[HALSTED] and node["kind"] == "repeater" and node["hops_away"] == 0
    assert node["contact_state"] == "pending"                          # found is not approved
    assert not st["asked"]                                             # depth 1: nobody is asked for neighbours
    assert any(e["type"] == "discover" for e in mesh.events)
    sent = [s for s in mesh.radio.fake.sent if s[0] == "discover"]
    assert sent and sent[0][1] == (1 << 2) | (1 << 4)


def test_walk_reads_neighbours_and_lets_my_repeater_scan_first(mesh):
    assert wait_for(lambda: mesh.radio.state == "connected")
    mesh.db.set_secret(nid(PILSEN), DEMO_ADMIN_PASSWORD)
    st = run(mesh, depth=3)
    asked = {a["node_id"]: a for a in st["asked"]}
    assert asked[nid(PILSEN)]["remote_scan"] and asked[nid(PILSEN)]["admin"]        # admin: it ran discover.neighbors
    assert asked[nid(LOOP)]["ok"] and not asked[nid(LOOP)]["remote_scan"]           # guest login: list only
    assert nid(STREETERVILLE) in asked                                              # a contact one hop out: asked too
    f = found(st)
    assert f[nid(BRONZEVILLE)]["how"] == "neighbour" and f[nid(BRONZEVILLE)]["hops"] == 2
    assert mesh.db.get_node(nid(BRONZEVILLE))["hops_away"] == 2
    # Halsted answered but is not a contact: it is not added (and so not asked) unless the user allows it
    assert any(s["node_id"] == nid(HALSTED) and "not a contact" in s["reason"] for s in st["skipped"])
    assert mesh.db.get_node(nid(HALSTED))["contact_state"] == "pending" and not st["added"]
    assert mesh.db.one("SELECT 1 FROM links WHERE from_id=? AND to_id=?", (nid(BRONZEVILLE), nid(STREETERVILLE)))


def test_adding_contacts_lets_the_walk_go_further(mesh):
    assert wait_for(lambda: mesh.radio.state == "connected")
    st = run(mesh, depth=4, add_contacts=True)
    assert nid(HALSTED) in {a["node_id"] for a in st["added"]}
    assert mesh.db.get_node(nid(HALSTED))["contact_state"] == "approved"
    assert KEYS[HALSTED] in mesh.radio.fake.contacts
    assert nid(HYDE_PARK) in found(st)                    # three repeaters out
    assert mesh.db.one("SELECT 1 FROM settings_log WHERE field='add (discover)'")


def test_advert_option_and_one_scan_at_a_time(mesh, monkeypatch):
    assert wait_for(lambda: mesh.radio.state == "connected")
    monkeypatch.setattr(dsc, "LISTEN_S", 1.0)
    calls = []
    orig = mesh.radio.fake.commands.send_advert

    async def advert(flood=False):
        calls.append(flood)
        return await orig(flood)

    mesh.radio.fake.commands.send_advert = advert
    mesh.radio.discovery.start(depth=1, advert="flood")
    with pytest.raises(dsc.DiscoveryBusy):
        mesh.radio.discovery.start(depth=1)
    mesh.radio.discovery.cancel()
    assert wait_for(lambda: not mesh.radio.discovery.status()["running"], 5)
    assert calls == [True]
    assert mesh.radio.discovery.status()["step"] == "Stopped"
    with pytest.raises(ValueError):
        mesh.radio.discovery.start(advert="loud")


def test_discover_api(mesh, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from loraread.web.app import create_app

    class Core:
        pass

    core = Core()
    core.db, core.bus, core.settings, core.modes = mesh.db, mesh.radio.bus, mesh.settings, mesh.modes
    core.radio, core.dispatcher, core.probes, core.export_dir = mesh.radio, mesh.dispatcher, mesh.probes, tmp_path
    core.home = lambda: (41.87, -87.65)
    assert wait_for(lambda: mesh.radio.state == "connected")
    with TestClient(create_app(core, ["127.0.0.1"], 39517)) as c:
        assert c.post("/api/meshcore/discover", json={"depth": "far"}).status_code == 400
        r = c.post("/api/meshcore/discover", json={"depth": 1})        # no manual mode needed: a diagnostic
        assert r.status_code == 200 and r.json()["running"]
        assert c.post("/api/meshcore/discover", json={"depth": 1}).status_code == 409
        assert wait_for(lambda: not c.get("/api/meshcore/discover").json()["running"], 10)
        assert len(c.get("/api/meshcore/discover").json()["found"]) == 3
        monkeypatch.setattr(dsc, "COOLDOWN_S", 60)
        r = c.post("/api/meshcore/discover", json={"depth": 1})
        assert r.status_code == 409 and "Wait" in r.json()["error"]


def test_walk_never_asks_chat_nodes(mesh, monkeypatch):
    """A neighbour list should hold repeaters only; if a chat node turns up, it is listed but never logged in to."""
    assert wait_for(lambda: mesh.radio.state == "connected")
    logins = []
    orig = mesh.radio.fake.commands.send_login_sync

    async def login(contact, password, min_timeout=0):
        logins.append(contact["public_key"][:12])
        return await orig(contact, password, min_timeout)

    mesh.radio.fake.commands.send_login_sync = login
    st = run(mesh, depth=3)
    assert nid("d4de3100e5f6") in found(st)                    # West Loop T1000, a chat node in Pilsen's list
    assert nid("d4de3100e5f6") not in logins and nid(PILSEN) in logins


def test_deep_scans_get_more_room_and_depth_is_capped(mesh):
    assert wait_for(lambda: mesh.radio.state == "connected")
    st = run(mesh, depth=99, add_contacts=True)
    assert st["options"]["depth"] == dsc.MAX_DEPTH == 7
    assert st["limits"] == {"repeaters": 50, "minutes": 60}
    assert nid(HYDE_PARK) in found(st)
    assert dsc.LIMITS[2][0] < dsc.LIMITS[4][0] < dsc.LIMITS[7][0]
