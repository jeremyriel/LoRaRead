"""Link checks ("probes"): ping and traceroute your nodes, on demand or on a schedule.

Meshtastic has no ICMP, so a *ping* is a tiny unicast packet sent with want_ack on PRIVATE_APP (nothing is shown
on the other node's screen). The destination's firmware answers with a ROUTING ACK, so:

  ok        ACK came back *from the destination*: end-to-end delivery confirmed, round-trip time measured
  reached   the destination answered with a routing error (e.g. PKI_UNKNOWN_PUBKEY) - it is alive and in range,
            but has a key/channel problem
  relayed   (intermediate flag) a neighbour was heard rebroadcasting it - the first hop works, still waiting
  failed:X  our radio gave up (MAX_RETRANSMIT after 3 retries, NO_ROUTE, ...)
  timeout   nothing came back within the timeout

A *traceroute* (TRACEROUTE_APP, want_response) also returns the hop-by-hop route and SNR in both directions.

Probes are diagnostics, not messages: they work in any mode (auto / LLM / off / manual) and never trigger replies.
Scheduled checks go through your ★ nodes one at a time, so they never pile up on air. ◆ friend nodes are checked
much less often (they're other people's radios and shared airtime), each one when its last check is old enough.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Callable

log = logging.getLogger(__name__)

PING_TIMEOUT_S = 120.0
TRACEROUTE_TIMEOUT_S = 120.0
FIRST_RUN_DELAY_S = 120.0
PING_PAYLOAD = b"LoRaRead ping"

SCHEMA = """
CREATE TABLE IF NOT EXISTS probes(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time REAL, node_id TEXT, kind TEXT, trigger TEXT, packet_id INTEGER,
    status TEXT, relayed INTEGER DEFAULT 0, rtt_s REAL, done_time REAL,
    hops INTEGER, snr REAL, rssi INTEGER, route TEXT, error TEXT,
    weak_from TEXT, weak_to TEXT
);
CREATE INDEX IF NOT EXISTS ix_probe_node ON probes(node_id, time);
"""


class LinkTester:
    def __init__(self, db, settings, bus, radio, clock: Callable[[], float] = time.time) -> None:
        self.db, self.settings, self.bus, self.radio, self.clock = db, settings, bus, radio, clock
        self._lock = threading.RLock()
        self._pending: dict[int, dict] = {}     # packet_id -> probe info
        self._starting: dict[int, dict] = {}    # probe id -> info, while waiting on the send queue
        self._queue: list[tuple[str, str, str]] = []  # (node_id, kind, trigger) for sequential runs
        self._next_run = clock() + FIRST_RUN_DELAY_S
        self._friends_after = clock() + FIRST_RUN_DELAY_S
        self._stop = threading.Event()
        with db._lock:
            db._conn.executescript(SCHEMA)
            cols = {r["name"] for r in db._conn.execute("PRAGMA table_info(probes)")}
            for c in ("weak_from", "weak_to"):
                if c not in cols:
                    db._conn.execute(f"ALTER TABLE probes ADD COLUMN {c} TEXT")
        # older traceroute probes: work out their weakest hop from the stored route
        for r in db.query("SELECT id, route FROM probes WHERE kind='traceroute' AND status='ok' "
                          "AND route IS NOT NULL AND weak_from IS NULL"):
            try:
                w = weakest_hop(json.loads(r["route"]))
            except ValueError:
                continue
            if w:
                db.execute("UPDATE probes SET snr=?, weak_from=?, weak_to=? WHERE id=?",
                           (w["snr"], w["from"], w["to"], r["id"]))
        # probes left pending by a previous run can never complete. They say nothing about the node, so they are
        # "abandoned" (ignored for signal, success rates and link-down), not failures. Also relabel older rows.
        db.execute("UPDATE probes SET status='abandoned', error='interrupted by a LoRaRead restart' "
                   "WHERE status='pending' OR (status='timeout' AND error='LoRaRead restarted')")

    # ---- lifecycle -------------------------------------------------------
    def start(self) -> None:
        def loop() -> None:
            while not self._stop.wait(2):
                try:
                    self.tick()
                except Exception:
                    log.exception("link check tick failed")
        threading.Thread(target=loop, name="link-checks", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    # ---- starting probes -------------------------------------------------
    def probe(self, dest: str, kind: str = "ping", trigger: str = "manual") -> int:
        """Send one ping/traceroute. Returns the probes-row id; results arrive as 'probe' events."""
        if kind not in ("ping", "traceroute"):
            raise ValueError("kind must be ping or traceroute")  # "auto" is resolved per node by run_all
        if not dest or dest == "^all" or dest == self.radio.my_id:
            raise ValueError("choose another node")
        now = self.clock()
        cur = self.db.execute("INSERT INTO probes(time,node_id,kind,trigger,status) VALUES(?,?,?,?,'pending')",
                              (now, dest, kind, trigger))
        pid_row = cur.lastrowid
        info = {"id": pid_row, "node_id": dest, "kind": kind, "trigger": trigger, "queued_at": now, "sent_at": None}
        with self._lock:
            self._starting[pid_row] = info
        self._publish(pid_row)

        def job(iface):
            custom = getattr(self.radio, "start_probe", None)
            if custom:
                return custom(iface, kind, dest, info, self)
            from meshtastic.protobuf import mesh_pb2, portnums_pb2

            if kind == "ping":
                p = iface.sendData(PING_PAYLOAD, destinationId=dest, portNum=portnums_pb2.PortNum.PRIVATE_APP,
                                   wantAck=True, wantResponse=False)
            else:
                try:
                    hl = iface.localNode.localConfig.lora.hop_limit or 3
                except Exception:
                    hl = 3
                p = iface.sendData(mesh_pb2.RouteDiscovery(), destinationId=dest,
                                   portNum=portnums_pb2.PortNum.TRACEROUTE_APP, wantResponse=True, hopLimit=hl)
            packet_id = getattr(p, "id", None)
            self.mark_sent(info, packet_id)
            return packet_id

        fut = self.radio.submit(job, tx=True)

        def done(f) -> None:
            if f.exception():
                with self._lock:
                    self._starting.pop(pid_row, None)
                self._finish(info, status="failed:send", error=str(f.exception()))

        fut.add_done_callback(done)
        return pid_row

    def mark_sent(self, info: dict, packet_id: int | None) -> None:
        """The probe is on the air: move it from "starting" to "waiting for an answer"."""
        with self._lock:
            self._starting.pop(info["id"], None)
            info["sent_at"] = self.clock()
            if packet_id:
                info["packet_id"] = packet_id
                self._pending[int(packet_id)] = info
        self.db.execute("UPDATE probes SET packet_id=? WHERE id=?", (packet_id, info["id"]))

    def finish(self, info: dict, status: str, error: str | None = None, **fields: Any) -> None:
        """Record a probe's result (used by backends that wait for their own answers)."""
        self._finish(info, status, error, **fields)

    def run_all(self, kind: str | None = None, trigger: str = "manual", group: str = "mine",
                older_than_s: float | None = None) -> list[str]:
        """Queue a check of every ★ node, or every ◆ friend (group="friends"), one at a time. Returns the node ids.
        older_than_s limits it to nodes not checked within that time (survives restarts; new friends are due at once).

        kind "auto": ping nodes we hear directly, traceroute the rest - a traceroute is the only probe that measures
        the hops *between* relays (each relay records the SNR it heard), e.g. r2 -> r1 as measured by r1."""
        kind = kind or self.settings.get("probe_kind") or "auto"
        flag = {"mine": "is_mine", "friends": "is_friend"}[group]
        rows = self.db.query(f"SELECT * FROM nodes WHERE {flag}=1 AND is_self=0 "
                             "ORDER BY priority DESC, long_name")
        if older_than_s is not None:
            recent = {r["node_id"] for r in self.db.query(
                "SELECT DISTINCT node_id FROM probes WHERE time>? AND status<>'abandoned'",
                (self.clock() - older_than_s,))}
            rows = [r for r in rows if r["node_id"] not in recent]
        with self._lock:
            queued = {q[0] for q in self._queue}
            for r in rows:
                if r["node_id"] in queued:
                    continue
                pick = getattr(self.radio, "probe_kind_for", None)
                if pick:        # not every network can traceroute every kind of node
                    k = pick(r, kind)
                    if not k:
                        continue
                else:
                    k = kind if kind != "auto" else ("ping" if r["hops_away"] == 0 else "traceroute")
                self._queue.append((r["node_id"], k, trigger))
        waiting = {q[0] for q in self._queue}
        return [r["node_id"] for r in rows if r["node_id"] in waiting]

    # ---- results (called from the radio's receive thread) ----------------
    def on_routing(self, request_id: int, from_id: str | None, error: str | None, meta: dict | None = None) -> bool:
        """A ROUTING packet answering one of our packets. Returns True if it belonged to a probe."""
        with self._lock:
            info = self._pending.get(int(request_id))
        if not info:
            return False
        meta = meta or {}
        dest = info["node_id"]
        if from_id == dest:
            if info["kind"] == "traceroute" and not error:
                return True   # plain ACK of the request; the route itself arrives on TRACEROUTE_APP
            status = "ok" if not error else "reached"
            self._finish(info, status=status, error=error, hops=meta.get("hops"), snr=meta.get("snr"),
                         rssi=meta.get("rssi"))
        elif error:
            self._finish(info, status=f"failed:{error}", error=error)
        else:  # implicit ACK: we heard a neighbour rebroadcast it
            self.db.execute("UPDATE probes SET relayed=1 WHERE id=?", (info["id"],))
            self._publish(info["id"])
        return True

    def on_traceroute(self, request_id: int, from_id: str | None, result: dict) -> bool:
        with self._lock:
            info = self._pending.get(int(request_id))
        if not info:
            return False
        route = result.get("route") or []
        stored = {k: result.get(k) for k in ("route", "route_back", "snr_towards", "snr_back")}
        weak = weakest_hop(stored) or {}
        # snr = the weakest hop anywhere on the round trip (that's the link that limits reaching the base station)
        self._finish(info, status="ok", hops=max(0, len(route) - 2) if route else None,
                     snr=weak.get("snr"), weak_from=weak.get("from"), weak_to=weak.get("to"),
                     route=json.dumps(stored))
        return True

    def _finish(self, info: dict, status: str, error: str | None = None, **fields: Any) -> None:
        with self._lock:
            if info.get("done"):
                return
            info["done"] = True
            if info.get("packet_id"):
                self._pending.pop(int(info["packet_id"]), None)
        now = self.clock()
        rtt = round(now - info["sent_at"], 2) if info.get("sent_at") and status in ("ok", "reached") else None
        cols = {"status": status, "error": error, "done_time": now, "rtt_s": rtt, **fields}
        cols = {k: v for k, v in cols.items() if v is not None or k in ("status", "done_time")}
        self.db.execute(f"UPDATE probes SET {', '.join(f'{k}=?' for k in cols)} WHERE id=?",
                        (*cols.values(), info["id"]))
        name = self.db.node_name(info["node_id"])
        log.info("%s %s: %s%s", info["kind"], name, status, f" in {rtt}s" if rtt else "")
        self._publish(info["id"])

    # ---- timer: timeouts + schedule --------------------------------------
    def tick(self) -> None:
        now = self.clock()
        with self._lock:
            infos = list(self._pending.values())
        for info in infos:
            limit = PING_TIMEOUT_S if info["kind"] == "ping" else TRACEROUTE_TIMEOUT_S
            if info.get("sent_at") and now - info["sent_at"] > limit:
                self._finish(info, status="timeout", error=f"no answer in {int(limit)} s")

        interval = float(self.settings.get("probe_interval_min") or 0)
        connected = getattr(self.radio, "state", None) == "connected"
        if interval > 0 and connected and now >= self._next_run:
            self._next_run = now + interval * 60
            self.run_all(trigger="scheduled")
        elif interval <= 0:
            self._next_run = now + FIRST_RUN_DELAY_S

        every = float(self.settings.get("friend_probe_interval_min") or 0) * 60
        if every > 0 and connected and now >= self._friends_after:
            with self._lock:
                idle = not (self._pending or self._starting or self._queue)
            if idle:  # my own nodes go first
                self.run_all(trigger="scheduled", group="friends", older_than_s=every)

        # sequential runs: start the next node only when nothing else is in flight
        with self._lock:
            busy = bool(self._pending or self._starting)
            nxt = self._queue.pop(0) if self._queue and not busy and connected else None
        if nxt:
            try:
                self.probe(*nxt)
            except Exception as e:
                log.warning("link check of %s not started: %s", nxt[0], e)

    # ---- reporting -------------------------------------------------------
    def _publish(self, probe_id: int) -> None:
        row = self.db.one("SELECT * FROM probes WHERE id=?", (probe_id,))
        if row:
            self.bus.publish("probe", _decode(row))

    def list(self, node_id: str | None = None, limit: int = 50) -> list[dict]:
        if node_id:
            rows = self.db.query("SELECT * FROM probes WHERE node_id=? ORDER BY time DESC LIMIT ?", (node_id, limit))
        else:
            rows = self.db.query("SELECT * FROM probes ORDER BY time DESC LIMIT ?", (limit,))
        return [_decode(r) for r in rows]

    def summary(self, hours: float = 24) -> dict:
        """Per node: last finished probe, success counts and average RTT over the window."""
        since = self.clock() - hours * 3600
        out: dict[str, dict] = {}
        for r in self.db.query(
                """SELECT node_id, COUNT(*) total,
                          SUM(CASE WHEN status IN ('ok','reached') THEN 1 ELSE 0 END) ok,
                          AVG(CASE WHEN status='ok' AND kind='ping' THEN rtt_s END) avg_rtt
                   FROM probes WHERE time>=? AND status NOT IN ('pending','abandoned') GROUP BY node_id""", (since,)):
            out[r["node_id"]] = {"total": r["total"], "ok": r["ok"],
                                 "avg_rtt_s": round(r["avg_rtt"], 2) if r["avg_rtt"] is not None else None}
        for r in self.db.query(
                """SELECT p.* FROM probes p JOIN (SELECT node_id, MAX(id) mid FROM probes WHERE status<>'abandoned'
                   GROUP BY node_id) m ON p.id = m.mid"""):
            out.setdefault(r["node_id"], {"total": 0, "ok": 0, "avg_rtt_s": None})["last"] = _decode(r)
        # last *finished* probe: what the signal indicator is based on (a pending one has no result yet)
        for r in self.db.query(
                """SELECT p.* FROM probes p JOIN (SELECT node_id, MAX(id) mid FROM probes
                   WHERE status NOT IN ('pending','abandoned') GROUP BY node_id) m ON p.id = m.mid"""):
            out.setdefault(r["node_id"], {"total": 0, "ok": 0, "avg_rtt_s": None})["last_done"] = _decode(r)
        # last successful traceroute: a ping only measures the last hop into the base station, so for relayed nodes the
        # indicator also takes the weakest hop this traceroute measured
        for r in self.db.query(
                """SELECT p.* FROM probes p JOIN (SELECT node_id, MAX(id) mid FROM probes
                   WHERE kind='traceroute' AND status='ok' GROUP BY node_id) m ON p.id = m.mid"""):
            out.setdefault(r["node_id"], {"total": 0, "ok": 0, "avg_rtt_s": None})["last_trace"] = _decode(r)
        return out

    def mesh_links(self) -> list[dict]:
        """Hop-by-hop signal between my own nodes (e.g. relay r1 <-> r2).

        `a_to_b` / `b_to_a` come from traceroutes: SNR measured by the *receiving* node and reported back. If the
        newest traceroute that crossed the hop came later and failed, the hop is reported down ("down_since").
        `heard` adds evidence that doesn't depend on which route the mesh picks for our traceroutes:
          - "neighborinfo": SNR the receiving node reported in its own NeighborInfo broadcast,
          - "relay": the receiving node rebroadcast a 1-hop packet from the sender to us (so it heard it directly);
            last time + count in the past 24 h. No SNR (we only see the relay's signal into this radio)."""
        # my nodes *and* this base station, so the whole chain base <-> relay A <-> relay B is covered
        mine = {r["node_id"] for r in self.db.query("SELECT node_id FROM nodes WHERE is_mine=1 OR is_self=1")}
        if getattr(self.radio, "my_id", None):
            mine.add(self.radio.my_id)
        pairs: dict[tuple[str, str], dict] = {}

        def pair(a: str, b: str) -> tuple[dict, str]:
            key = tuple(sorted((a, b)))
            p = pairs.setdefault(key, {"a": key[0], "b": key[1], "a_to_b": None, "b_to_a": None, "down_since": None,
                                       "heard": {"a_to_b": {}, "b_to_a": {}}})
            return p, "a_to_b" if a == key[0] else "b_to_a"

        for r in self.db.query("SELECT * FROM links WHERE source IN ('traceroute','neighborinfo','relay')"):
            a, b = r["from_id"], r["to_id"]
            if a not in mine or b not in mine:
                continue
            p, d = pair(a, b)
            if r["source"] == "traceroute":
                p[d] = {"snr": r["snr"], "time": r["time"]}
            elif r["source"] == "neighborinfo":
                p["heard"][d]["neighborinfo"] = {"snr": r["snr"], "time": r["time"]}
        day = time.time() - 86400
        for r in self.db.query("SELECT from_id, relay_node, COUNT(*) n, MAX(rx_time) t FROM packets "
                               "WHERE hops=1 AND relay_node IS NOT NULL AND via_mqtt=0 AND rx_time>=? "
                               "GROUP BY from_id, relay_node", (day,)):
            if r["from_id"] not in mine:
                continue
            relayer = self.db.node_by_last_byte(r["relay_node"], among=mine)
            if relayer not in mine or relayer == r["from_id"] or relayer == getattr(self.radio, "my_id", None):
                continue
            p, d = pair(r["from_id"], relayer)
            p["heard"][d]["relay"] = {"time": r["t"], "count_24h": r["n"]}
        # relay links without a matching packet row: older than 24 h, or a network that doesn't log the relay byte
        for r in self.db.query("SELECT from_id, to_id, time FROM links WHERE source='relay'"):
            if r["from_id"] in mine and r["to_id"] in mine:   # keep the last time, count 0
                p, d = pair(r["from_id"], r["to_id"])
                p["heard"][d].setdefault("relay", {"time": r["time"], "count_24h": 0})
        if not pairs:
            return []
        # A hop is "down" when the node at its FAR end (farther from this radio) fails its latest check after the
        # hop was measured. If that far node still answers, the hop works even if something beyond it failed
        # (e.g. base <-> relay A stays up when only relay B is unreachable).
        me = getattr(self.radio, "my_id", None)
        trs = self.db.query("SELECT route FROM traceroutes ORDER BY time DESC LIMIT 200")
        for key, p in pairs.items():
            if not (p["a_to_b"] or p["b_to_a"]):
                continue  # no traceroute over this hop: nothing to call down
            measured = max(d["time"] for d in (p["a_to_b"], p["b_to_a"]) if d)
            far = None
            if me in key:
                far = key[0] if key[1] == me else key[1]
            else:
                for t in trs:  # position along an outbound route tells which end is farther
                    route = json.loads(t["route"])
                    if key[0] in route and key[1] in route:
                        far = max(key, key=route.index)
                        break
            if far is None:
                continue
            last = self.db.one("SELECT status, time FROM probes WHERE node_id=? "
                               "AND status NOT IN ('pending','abandoned') ORDER BY id DESC LIMIT 1", (far,))
            if last and last["status"] not in ("ok", "reached") and last["time"] > measured:
                p["down_since"] = last["time"]
                p["down_target"] = far
        return list(pairs.values())

    def status(self) -> dict:
        with self._lock:
            return {"in_flight": len(self._pending) + len(self._starting), "queued": len(self._queue),
                    "next_run": self._next_run if float(self.settings.get("probe_interval_min") or 0) > 0 else None}


def trace_hops(r: dict) -> list[dict]:
    """Every hop of a traceroute with its SNR, as measured by the receiving node (unknown SNRs skipped)."""
    out = []
    for path, snrs, d in ((r.get("route") or [], r.get("snr_towards") or [], "out"),
                          (r.get("route_back") or [], r.get("snr_back") or [], "back")):
        for i in range(len(path) - 1):
            snr = snrs[i] if i < len(snrs) else None
            if snr is not None and snr > -32:  # -32 = firmware's "unknown" (-128/4) in rows stored before the fix
                out.append({"from": path[i], "to": path[i + 1], "snr": snr, "dir": d})
    return out


def weakest_hop(r: dict) -> dict | None:
    hops = trace_hops(r)
    return min(hops, key=lambda h: h["snr"]) if hops else None


def _decode(row: dict) -> dict:
    row = dict(row)
    if row.get("route"):
        try:
            row["route"] = json.loads(row["route"])
        except ValueError:
            pass
    return row
