"""Finding MeshCore nodes: who is around, and who is further out.

Three tools, run as one job:

1. Nearby: a zero-hop *node discover request* (control packet, firmware v1.9+). Every repeater and sensor that
   hears it answers after a short random delay with its public key and the SNR it heard us at. Chat nodes and
   room servers never answer, so they are found by their adverts only.
2. Announce (optional): an advert of this radio, zero-hop or flooded across the mesh, so distant companions add
   us and their own adverts / messages can reach back.
3. Further out: ask each repeater we can log in to (saved password, else the blank guest login) for its
   neighbour list: the repeaters it hears directly. A repeater we hold the admin password for first runs its own
   discover (`discover.neighbors`) so the list is fresh. Each neighbour is one hop further away; the walk goes
   on to `depth`. A repeater must be in the radio's contact list to be asked anything, so a repeater found on
   the way is only explored when the user allowed adding them as contacts.

Everything found goes into the nodes table and the link graph, like any other packet.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import threading
import time
from typing import TYPE_CHECKING, Any

from .processor import ID_LEN, KINDS, node_id_of

if TYPE_CHECKING:
    from .radio import MeshCoreRadio

log = logging.getLogger(__name__)

ANSWER_TYPES = (2, 4)                         # repeaters and sensors answer a discover request
DISCOVER_FILTER = sum(1 << t for t in ANSWER_TYPES)
LISTEN_S = 15.0                               # answers come with a random delay (up to ~4x a retransmit delay)
REMOTE_SCAN_WAIT_S = 15.0                     # a repeater's own discover, before its neighbour list is read
MAX_DEPTH = 7                                 # 6 repeaters out
# a deeper scan may ask more repeaters and run longer: (most repeaters asked, minutes)
LIMITS = {1: (0, 5), 2: (12, 15), 3: (12, 15), 4: (20, 25), 5: (30, 35), 6: (40, 45), 7: (50, 60)}
FREE_SLOTS_KEPT = 5                           # contact slots never filled by adding repeaters during a scan
COOLDOWN_S = 30.0                             # repeaters accept only 4 discover requests per 2 minutes


class DiscoveryBusy(RuntimeError):
    pass


def contact_from_key(key: str, kind: int = 2, node: dict | None = None) -> dict:
    """A contact record for a node known only by its key (no advert heard yet): flood-routed until a path is
    learnt. The radio replaces the name and position with the node's own at its next advert."""
    node = node or {}
    name = (node.get("long_name") or key[:ID_LEN])[:31]
    return {"public_key": key, "type": kind, "flags": 0, "out_path_len": -1, "out_path_hash_mode": 0,
            "out_path": "", "adv_name": name, "last_advert": 0,
            "adv_lat": float(node.get("lat") or 0.0), "adv_lon": float(node.get("lon") or 0.0)}


class Discovery:
    def __init__(self, radio: "MeshCoreRadio") -> None:
        self.radio = radio
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._state: dict[str, Any] = {"running": False}
        self._finished_at = 0.0

    # ---- for the web API (any thread) ----------------------------------------
    def status(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self._state, default=str))

    def start(self, depth: int = 2, advert: str = "none", add_contacts: bool = False,
              remote_scan: bool = True) -> dict:
        radio = self.radio
        if radio.state != "connected" or radio.iface is None:
            raise RuntimeError(f"Radio not connected ({radio.state}).")
        depth = max(1, min(MAX_DEPTH, int(depth)))
        if advert not in ("none", "zero", "flood"):
            raise ValueError("advert must be none, zero or flood")
        with self._lock:
            if self._state.get("running"):
                raise DiscoveryBusy("A scan is already running.")
            wait = COOLDOWN_S - (time.time() - self._finished_at)
            if wait > 0:
                raise DiscoveryBusy(f"Wait {wait:.0f} s: repeaters answer only a few discover requests a minute.")
            self._cancel.clear()
            self._state = {"running": True, "started": time.time(), "finished": None, "error": None,
                           "limits": {"repeaters": LIMITS[depth][0], "minutes": LIMITS[depth][1]},
                           "options": {"depth": depth, "advert": advert, "add_contacts": bool(add_contacts),
                                       "remote_scan": bool(remote_scan)},
                           "step": "Starting", "found": [], "asked": [], "skipped": [], "added": []}
        self._publish()
        radio._spawn(self._job(radio.iface.mc, depth, advert, bool(add_contacts), bool(remote_scan)))
        return self.status()

    def cancel(self) -> dict:
        self._cancel.set()
        return self.status()

    # ---- bookkeeping ------------------------------------------------------------
    def _publish(self) -> None:
        self.radio.bus.publish("discover", self.status())

    def _step(self, text: str) -> None:
        with self._lock:
            self._state["step"] = text
        log.info("discover: %s", text)
        self._publish()

    def _add(self, field: str, item: dict) -> None:
        with self._lock:
            self._state[field].append(item)
        self._publish()

    def _found(self, node_id: str) -> dict | None:
        return next((f for f in self._state["found"] if f["node_id"] == node_id), None)

    def _note_found(self, node_id: str, **info: Any) -> None:
        db = self.radio.db
        with self._lock:
            known = self._found(node_id)
            if known:
                for k, v in info.items():
                    if v is not None and known.get(k) is None:
                        known[k] = v
            else:
                node = db.get_node(node_id) or {}
                self._state["found"].append({
                    "node_id": node_id, "name": node.get("long_name"), "kind": node.get("kind"),
                    "contact_state": node.get("contact_state"), "new": info.pop("new", False), **info})
        self._publish()

    def _stopped(self, deadline: float) -> bool:
        return self._cancel.is_set() or time.time() > deadline

    # ---- the job (on the radio's event loop) ----------------------------------------
    async def _job(self, mc: Any, depth: int, advert: str, add_contacts: bool, remote_scan: bool) -> None:
        deadline = time.time() + LIMITS[depth][1] * 60
        try:
            if advert != "none":
                self._step("Sending this radio's advert" + (" across the mesh" if advert == "flood" else ""))
                from .radio import check
                check(await mc.commands.send_advert(flood=advert == "flood"), "advert")
            self._step("Asking nearby repeaters and sensors to answer")
            nearby = await self.nearby(mc, LISTEN_S)
            if depth > 1 and not self._stopped(deadline):
                await self._walk(mc, nearby, depth, add_contacts, remote_scan, deadline)
            if self._cancel.is_set():
                self._step("Stopped")
            else:
                n = len(self._state["found"])
                self._step(f"Done: {n} node{'s' if n != 1 else ''} found")
        except Exception as e:
            log.warning("discover failed: %s", e)
            with self._lock:
                self._state["error"] = str(e)
        finally:
            with self._lock:
                self._state["running"] = False
                self._state["finished"] = time.time()
                self._finished_at = time.time()
            self._publish()
            self.radio.bus.publish("nodes_synced", {"count": None})

    async def nearby(self, mc: Any, listen_s: float) -> list[str]:
        """One discover request; every answer heard within listen_s. Returns the node ids that answered."""
        from meshcore import EventType

        from .radio import check

        radio = self.radio
        tag = random.randint(1, 0xFFFFFFFF)
        tag_hex = tag.to_bytes(4, "little").hex()
        answered: list[str] = []

        async def on_answer(event: Any) -> None:
            p = event.payload or {}
            if p.get("tag") != tag_hex:
                return
            key = (p.get("pubkey") or "").lower()
            if len(key) < ID_LEN:
                return
            nid = node_id_of(key)
            if nid == radio.my_id or nid in answered:
                return
            answered.append(nid)
            try:
                self._record_answer(nid, key, p)
            except Exception:
                log.exception("discover answer from %s", nid)

        sub = mc.subscribe(EventType.DISCOVER_RESPONSE, on_answer)
        try:
            check(await mc.commands.send_node_discover_req(DISCOVER_FILTER, prefix_only=False, tag=tag),
                  "discover request (needs MeshCore companion firmware v1.9 or newer)")
            end = time.time() + listen_s
            while time.time() < end and not self._cancel.is_set():
                await asyncio.sleep(0.25)
        finally:
            if sub is not None and hasattr(sub, "unsubscribe"):
                sub.unsubscribe()
        return answered

    def _record_answer(self, nid: str, key: str, p: dict) -> None:
        radio, db = self.radio, self.radio.db
        now = time.time()
        known = db.get_node(nid)
        kind = KINDS.get(int(p.get("node_type") or 0))
        db.upsert_node(nid, pubkey=key if len(key) == 64 else None, kind=kind,
                       role=kind.upper() if kind and not (known or {}).get("role") else None,
                       last_seen=now, last_snr=p.get("SNR"), last_rssi=p.get("RSSI"), hops_away=0)
        node = db.get_node(nid)
        if not node.get("contact_state"):
            db.upsert_node(nid, contact_state="pending")
        if radio.my_id:
            db.upsert_link(nid, radio.my_id, "direct", p.get("SNR"), now)
        self._note_found(nid, how="answered", via=None, hops=0, snr=p.get("SNR"), rssi=p.get("RSSI"),
                         snr_in=p.get("SNR_in"), new=known is None)
        radio.bus.publish("node", db.get_node(nid))

    # ---- further out -------------------------------------------------------------------
    def _seeds(self, nearby: list[str]) -> list[tuple[str, int]]:
        """Where the walk starts: the repeaters that answered (0 hops), then my repeater contacts with a
        saved login, nearest first."""
        db = self.radio.db
        seeds = [(n, 0) for n in nearby if (db.get_node(n) or {}).get("kind") == "repeater"]
        have = {n for n, _ in seeds}
        secrets = set(db.secret_nodes())
        rows = db.query("SELECT node_id, hops_away, is_mine FROM nodes WHERE kind='repeater' "
                        "AND contact_state='approved'")
        extra = [(r["node_id"], r["hops_away"] if r["hops_away"] is not None else 1) for r in rows
                 if r["node_id"] not in have and (r["node_id"] in secrets or r["is_mine"])]
        return seeds + sorted(extra, key=lambda s: s[1])

    async def _walk(self, mc: Any, nearby: list[str], depth: int, add_contacts: bool, remote_scan: bool,
                    deadline: float) -> None:
        queue = self._seeds(nearby)
        seen = {n for n, _ in queue}
        asked = 0
        while queue and not self._stopped(deadline):
            nid, hops = queue.pop(0)
            if hops > depth - 2:
                continue
            if (self.radio.db.get_node(nid) or {}).get("kind") not in (None, "repeater"):
                continue                     # only repeaters keep neighbour lists
            if asked >= LIMITS[depth][0]:
                self._add("skipped", {"node_id": nid, "name": self.radio.db.node_name(nid),
                                      "reason": f"limit of {LIMITS[depth][0]} repeaters for this scan"})
                continue
            contact = await self._contact_for(mc, nid, add_contacts)
            if contact is None:
                continue
            asked += 1
            for other in await self._ask(mc, nid, contact, hops, remote_scan, add_contacts):
                if other not in seen:
                    seen.add(other)
                    queue.append((other, hops + 1))

    async def _contact_for(self, mc: Any, nid: str, add_contacts: bool) -> dict | None:
        radio, db = self.radio, self.radio.db
        node = db.get_node(nid) or {}
        name = db.node_name(nid)
        if node.get("contact_state") == "approved" and node.get("contact_json"):
            return json.loads(node["contact_json"])
        if not add_contacts:
            self._add("skipped", {"node_id": nid, "name": name, "reason": "not a contact (allow adding to explore it)"})
            return None
        key = node.get("pubkey") or ""
        if len(key) != 64:
            self._add("skipped", {"node_id": nid, "name": name, "reason": "only part of its key is known"})
            return None
        used = db.one("SELECT COUNT(*) n FROM nodes WHERE contact_state='approved'")["n"]
        room = int(radio.info.get("max_contacts") or 100) - used
        if room <= FREE_SLOTS_KEPT:
            self._add("skipped", {"node_id": nid, "name": name, "reason": "the radio's contact list is nearly full"})
            return None
        contact = json.loads(node["contact_json"]) if node.get("contact_json") else contact_from_key(key, 2, node)
        from .radio import check
        check(await mc.commands.add_contact(contact), "adding the contact")
        db.upsert_node(nid, contact_state="approved", contact_json=json.dumps(contact, default=str))
        db.log_setting("contacts", "add (discover)", None, name)
        self._add("added", {"node_id": nid, "name": name})
        radio.bus.publish("node", db.get_node(nid))
        return contact

    async def _ask(self, mc: Any, nid: str, contact: dict, hops: int, remote_scan: bool,
                   add_contacts: bool) -> list[str]:
        """Log in to one repeater, maybe let it discover, read its neighbours. Returns their node ids."""
        radio, db = self.radio, self.radio.db
        name = db.node_name(nid)
        entry: dict[str, Any] = {"node_id": nid, "name": name, "hops": hops, "ok": False, "neighbours": 0,
                                 "remote_scan": False, "error": None}
        self._step(f"Logging in to {name}")
        password = db.get_secret(nid)
        login = await mc.commands.send_login_sync(contact, password or "", min_timeout=10)
        if login is None:
            entry["error"] = "no answer to the login" + ("" if password else " (no password saved; guest login refused?)")
            self._add("asked", entry)
            return []
        admin = bool((login.payload or {}).get("is_admin"))
        if admin and remote_scan:
            self._step(f"{name} is looking for its own neighbours")
            sent = await mc.commands.send_cmd(contact, "discover.neighbors")
            if sent is not None and "ERROR" not in str(getattr(sent, "type", "")):
                entry["remote_scan"] = True
                end = time.time() + REMOTE_SCAN_WAIT_S
                while time.time() < end and not self._cancel.is_set():
                    await asyncio.sleep(0.25)
        self._step(f"Reading {name}'s neighbour list")
        res = await mc.commands.fetch_all_neighbours(contact, order_by=2,
                                                     pubkey_prefix_length=32 if add_contacts else 8,
                                                     min_timeout=15)
        if not res:
            entry["error"] = "no neighbour list came back"
            self._add("asked", entry)
            return []
        items = res.get("neighbours") or []
        radio.processor.neighbours(nid, items)
        out = []
        now = time.time()
        for n in items:
            key = (n.get("pubkey") or "").lower()
            other = node_id_of(key) if len(key) >= ID_LEN else radio.processor.resolve_prefix(key)
            if not other or other == radio.my_id:
                continue
            known = db.get_node(other) or {}
            fresh = not known.get("kind") and not known.get("long_name")
            db.upsert_node(other, pubkey=key if len(key) == 64 else None,
                           kind=None if known.get("kind") else "repeater",
                           role=None if known.get("role") else "REPEATER",
                           hops_away=hops + 1 if known.get("hops_away") is None else None,
                           last_seen=now - max(0, n.get("secs_ago") or 0))
            if not (db.get_node(other) or {}).get("contact_state"):
                db.upsert_node(other, contact_state="pending")
            self._note_found(other, how="neighbour", via=nid, via_name=name, hops=hops + 1,
                             snr=n.get("snr"), new=fresh)
            radio.bus.publish("node", db.get_node(other))
            out.append(other)
        entry.update(ok=True, neighbours=len(items), admin=admin)
        self._add("asked", entry)
        return out
