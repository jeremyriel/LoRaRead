"""SQLite storage. One shared connection guarded by a lock (writes come from several threads)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes(
    node_id TEXT PRIMARY KEY,
    num INTEGER,
    long_name TEXT, short_name TEXT, hw_model TEXT, role TEXT,
    is_self INTEGER DEFAULT 0,
    is_mine INTEGER DEFAULT 0,
    is_friend INTEGER DEFAULT 0,      -- someone else's node I keep an eye on (never together with is_mine)
    priority INTEGER DEFAULT 0,
    notes TEXT,
    first_seen REAL, last_seen REAL,
    last_snr REAL, last_rssi INTEGER, hops_away INTEGER, via_mqtt INTEGER DEFAULT 0,
    lat REAL, lon REAL, alt REAL, pos_time REAL,
    battery INTEGER, voltage REAL, ch_util REAL, air_util_tx REAL, uptime INTEGER,
    temperature REAL, humidity REAL, pressure REAL
);
CREATE TABLE IF NOT EXISTS messages(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    packet_id INTEGER,
    rx_time REAL NOT NULL,
    direction TEXT NOT NULL,          -- in | out
    from_id TEXT, to_id TEXT,
    channel INTEGER DEFAULT 0,
    is_dm INTEGER DEFAULT 0,
    text TEXT,
    snr REAL, rssi INTEGER, hops INTEGER, via_mqtt INTEGER DEFAULT 0,
    reply_to INTEGER,
    status TEXT,                      -- received | queued | sent | relayed | acked | failed
    source TEXT                       -- mesh | auto | llm | manual
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_msg_in ON messages(from_id, packet_id)
    WHERE direction = 'in' AND packet_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_msg_time ON messages(rx_time);
CREATE INDEX IF NOT EXISTS ix_msg_from ON messages(from_id);
CREATE INDEX IF NOT EXISTS ix_msg_to ON messages(to_id);
CREATE INDEX IF NOT EXISTS ix_msg_out_pid ON messages(packet_id) WHERE direction = 'out';

CREATE TABLE IF NOT EXISTS packets(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rx_time REAL, from_id TEXT, to_id TEXT, portnum TEXT, channel INTEGER,
    snr REAL, rssi INTEGER, hops INTEGER, via_mqtt INTEGER DEFAULT 0,
    relay_node INTEGER
);
CREATE INDEX IF NOT EXISTS ix_pkt_time ON packets(rx_time);

CREATE TABLE IF NOT EXISTS telemetry(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id TEXT, time REAL, kind TEXT, data TEXT
);
CREATE INDEX IF NOT EXISTS ix_tel_node ON telemetry(node_id, time);

CREATE TABLE IF NOT EXISTS positions(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id TEXT, time REAL, lat REAL, lon REAL, alt REAL
);
CREATE INDEX IF NOT EXISTS ix_pos_node ON positions(node_id, time);

CREATE TABLE IF NOT EXISTS links(
    from_id TEXT, to_id TEXT, source TEXT,
    snr REAL, time REAL,
    PRIMARY KEY(from_id, to_id, source)
);

CREATE TABLE IF NOT EXISTS traceroutes(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time REAL, target TEXT, route TEXT, route_back TEXT
);

CREATE TABLE IF NOT EXISTS settings_log(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time REAL, scope TEXT, field TEXT, old TEXT, new TEXT
);

CREATE TABLE IF NOT EXISTS app_settings(key TEXT PRIMARY KEY, value TEXT);
"""

NODE_UPDATABLE = {
    "num", "long_name", "short_name", "hw_model", "role", "is_self", "last_snr", "last_rssi",
    "hops_away", "via_mqtt", "lat", "lon", "alt", "pos_time", "battery", "voltage", "ch_util",
    "air_util_tx", "uptime", "temperature", "humidity", "pressure", "last_seen",
    "pubkey", "kind", "contact_state", "contact_json",   # MeshCore
}


class Database:
    def __init__(self, path: str | Path) -> None:
        path = Path(path)
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        if "is_friend" not in {r["name"] for r in self._conn.execute("PRAGMA table_info(nodes)")}:
            self._conn.execute("ALTER TABLE nodes ADD COLUMN is_friend INTEGER DEFAULT 0")
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(messages)")}
        if "reply_status" not in cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN reply_status TEXT")
        # last byte of the node that relayed a packet to us (firmware 2.6+); tells which relay heard the sender
        if "relay_node" not in {r["name"] for r in self._conn.execute("PRAGMA table_info(packets)")}:
            self._conn.execute("ALTER TABLE packets ADD COLUMN relay_node INTEGER")
        # MeshCore: full public key, node kind, whether it is in the radio's contact list; sender of channel messages
        node_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(nodes)")}
        for c in ("pubkey", "kind", "contact_state", "contact_json"):
            if c not in node_cols:
                self._conn.execute(f"ALTER TABLE nodes ADD COLUMN {c} TEXT")
        if "sender_name" not in {r["name"] for r in self._conn.execute("PRAGMA table_info(messages)")}:
            self._conn.execute("ALTER TABLE messages ADD COLUMN sender_name TEXT")
        # repeater / room server passwords; write-only through the API
        self._conn.execute("CREATE TABLE IF NOT EXISTS node_secrets(node_id TEXT PRIMARY KEY, password TEXT)")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS link_gaps(id INTEGER PRIMARY KEY AUTOINCREMENT, start REAL, end REAL, reason TEXT)"
        )

    # ---- remote login passwords (MeshCore repeaters / rooms) ---------------
    def get_secret(self, node_id: str) -> str | None:
        row = self.one("SELECT password FROM node_secrets WHERE node_id=?", (node_id,))
        return row["password"] if row else None

    def set_secret(self, node_id: str, password: str | None) -> None:
        if password is None:
            self.execute("DELETE FROM node_secrets WHERE node_id=?", (node_id,))
        else:
            self.execute("INSERT INTO node_secrets(node_id,password) VALUES(?,?) "
                         "ON CONFLICT(node_id) DO UPDATE SET password=excluded.password", (node_id, password))

    def secret_nodes(self) -> set[str]:
        return {r["node_id"] for r in self.query("SELECT node_id FROM node_secrets")}

    # ---- coverage gaps (times LoRaRead could not hear the radio) ----------
    def add_gap(self, start: float, end: float, reason: str) -> int:
        cur = self.execute("INSERT INTO link_gaps(start,end,reason) VALUES(?,?,?)", (start, end, reason))
        return cur.lastrowid

    def list_gaps(self, limit: int = 20) -> list[dict]:
        return self.query("SELECT * FROM link_gaps ORDER BY start DESC LIMIT ?", (limit,))

    # ---- low level -------------------------------------------------------
    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, tuple(params))

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- nodes -----------------------------------------------------------
    def upsert_node(self, node_id: str, **fields: Any) -> None:
        """Insert or update a node. None values never overwrite existing data.
        last_seen only moves forward."""
        if not node_id:
            return
        fields = {k: v for k, v in fields.items() if k in NODE_UPDATABLE and v is not None}
        now = time.time()
        with self._lock:
            exists = self._conn.execute("SELECT last_seen FROM nodes WHERE node_id=?", (node_id,)).fetchone()
            if not exists:
                cols = ["node_id", "first_seen"] + list(fields)
                vals = [node_id, fields.get("last_seen", now)] + list(fields.values())
                self._conn.execute(
                    f"INSERT INTO nodes({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals
                )
                return
            if "last_seen" in fields and exists["last_seen"] and fields["last_seen"] < exists["last_seen"]:
                fields.pop("last_seen")
            if fields:
                sets = ",".join(f"{k}=?" for k in fields)
                self._conn.execute(f"UPDATE nodes SET {sets} WHERE node_id=?", [*fields.values(), node_id])

    def set_node_flags(self, node_id: str, is_mine: bool | None = None, priority: int | None = None,
                       notes: str | None = None, is_friend: bool | None = None) -> None:
        """A node is mine, a friend or neither: setting one of the two clears the other."""
        self.upsert_node(node_id)
        if is_friend is not None:
            self.execute("UPDATE nodes SET is_friend=? WHERE node_id=?", (int(is_friend), node_id))
            if is_friend:
                self.execute("UPDATE nodes SET is_mine=0 WHERE node_id=?", (node_id,))
        if is_mine is not None:
            self.execute("UPDATE nodes SET is_mine=? WHERE node_id=?", (int(is_mine), node_id))
            if is_mine:
                self.execute("UPDATE nodes SET is_friend=0 WHERE node_id=?", (node_id,))
        if priority is not None:
            self.execute("UPDATE nodes SET priority=? WHERE node_id=?", (int(priority), node_id))
        if notes is not None:
            self.execute("UPDATE nodes SET notes=? WHERE node_id=?", (notes, node_id))

    def get_node(self, node_id: str) -> dict | None:
        return self.one("SELECT * FROM nodes WHERE node_id=?", (node_id,))

    def list_nodes(self) -> list[dict]:
        return self.query(
            "SELECT * FROM nodes ORDER BY is_self DESC, is_mine DESC, priority DESC, last_seen DESC"
        )

    def node_name(self, node_id: str | None) -> str:
        if not node_id:
            return "?"
        if node_id == "^all":
            return "Broadcast"
        n = self.get_node(node_id)
        if n and (n.get("long_name") or n.get("short_name")):
            return n.get("long_name") or n.get("short_name")
        return node_id

    # ---- messages --------------------------------------------------------
    def insert_message(self, **m: Any) -> int | None:
        cols = list(m)
        with self._lock:
            cur = self._conn.execute(
                f"INSERT OR IGNORE INTO messages({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                list(m.values()),
            )
            return cur.lastrowid if cur.rowcount else None

    def update_message(self, msg_id: int, **fields: Any) -> None:
        if not fields:
            return
        sets = ",".join(f"{k}=?" for k in fields)
        self.execute(f"UPDATE messages SET {sets} WHERE id=?", [*fields.values(), msg_id])

    def get_message(self, msg_id: int) -> dict | None:
        return self.one("SELECT * FROM messages WHERE id=?", (msg_id,))

    def find_out_message_by_packet(self, packet_id: int) -> dict | None:
        return self.one(
            "SELECT * FROM messages WHERE direction='out' AND packet_id=? ORDER BY id DESC LIMIT 1",
            (packet_id,),
        )

    @staticmethod
    def conversation_filter(conv: str, my_id: str | None) -> tuple[str, list]:
        """conv = 'dm:!abcd1234' or 'ch:0' -> (where-clause, params)."""
        kind, _, key = conv.partition(":")
        if kind == "dm":
            return ("is_dm=1 AND (from_id=? OR to_id=?)", [key, key])
        if kind == "ch":
            return ("is_dm=0 AND channel=?", [int(key)])
        if kind == "all":
            return ("1=1", [])
        raise ValueError(f"bad conversation key {conv!r}")

    def conversation_messages(self, conv: str, my_id: str | None = None, since: float | None = None,
                              until: float | None = None, limit: int | None = None,
                              search: str | None = None) -> list[dict]:
        where, params = self.conversation_filter(conv, my_id)
        if since:
            where += " AND rx_time>=?"
            params.append(since)
        if until:
            where += " AND rx_time<=?"
            params.append(until)
        if search:
            where += " AND text LIKE ?"
            params.append(f"%{search}%")
        sql = f"SELECT * FROM messages WHERE {where} ORDER BY rx_time DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        rows = self.query(sql, params)
        rows.reverse()
        return rows

    def conversations(self) -> list[dict]:
        dms = self.query(
            """SELECT CASE WHEN direction='in' THEN from_id ELSE to_id END AS peer,
                      COUNT(*) AS count, MAX(rx_time) AS last_time,
                      SUM(CASE WHEN direction='in' THEN 1 ELSE 0 END) AS incoming
               FROM messages WHERE is_dm=1 GROUP BY peer ORDER BY last_time DESC"""
        )
        chans = self.query(
            """SELECT channel, COUNT(*) AS count, MAX(rx_time) AS last_time
               FROM messages WHERE is_dm=0 GROUP BY channel ORDER BY channel"""
        )
        out = []
        for c in chans:
            out.append({"key": f"ch:{c['channel']}", "kind": "channel", "channel": c["channel"],
                        "count": c["count"], "last_time": c["last_time"]})
        for d in dms:
            out.append({"key": f"dm:{d['peer']}", "kind": "dm", "peer": d["peer"],
                        "name": self.node_name(d["peer"]), "count": d["count"],
                        "incoming": d["incoming"], "last_time": d["last_time"]})
        return out

    def recent_messages(self, limit: int = 50) -> list[dict]:
        rows = self.query("SELECT * FROM messages ORDER BY rx_time DESC LIMIT ?", (limit,))
        rows.reverse()
        return rows

    # ---- packets / telemetry / positions / links -------------------------
    def log_packet(self, **p: Any) -> None:
        cols = list(p)
        self.execute(f"INSERT INTO packets({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                     list(p.values()))

    def add_telemetry(self, node_id: str, kind: str, data: dict, t: float | None = None) -> None:
        self.execute("INSERT INTO telemetry(node_id,time,kind,data) VALUES(?,?,?,?)",
                     (node_id, t or time.time(), kind, json.dumps(data, default=str)))

    def telemetry_series(self, node_id: str, since: float | None = None, limit: int = 500) -> list[dict]:
        rows = self.query(
            "SELECT time, kind, data FROM telemetry WHERE node_id=? AND time>=? ORDER BY time DESC LIMIT ?",
            (node_id, since or 0, limit),
        )
        for r in rows:
            r["data"] = json.loads(r["data"])
        rows.reverse()
        return rows

    def add_position(self, node_id: str, lat: float, lon: float, alt: float | None, t: float | None = None) -> None:
        t = t or time.time()
        last = self.one("SELECT lat, lon FROM positions WHERE node_id=? ORDER BY time DESC LIMIT 1", (node_id,))
        if last and abs(last["lat"] - lat) < 1e-6 and abs(last["lon"] - lon) < 1e-6:
            return  # unchanged, don't bloat history
        self.execute("INSERT INTO positions(node_id,time,lat,lon,alt) VALUES(?,?,?,?,?)", (node_id, t, lat, lon, alt))

    def position_history(self, node_id: str, limit: int = 200) -> list[dict]:
        rows = self.query("SELECT time, lat, lon, alt FROM positions WHERE node_id=? ORDER BY time DESC LIMIT ?",
                          (node_id, limit))
        rows.reverse()
        return rows

    def upsert_link(self, from_id: str, to_id: str, source: str, snr: float | None = None,
                    t: float | None = None) -> None:
        if not from_id or not to_id or from_id == to_id:
            return
        self.execute(
            """INSERT INTO links(from_id,to_id,source,snr,time) VALUES(?,?,?,?,?)
               ON CONFLICT(from_id,to_id,source) DO UPDATE SET snr=excluded.snr, time=excluded.time""",
            (from_id, to_id, source, snr, t or time.time()),
        )

    def node_by_last_byte(self, byte: int, among: set[str] | None = None) -> str | None:
        """Resolve a relay_node byte (low 8 bits of a node number) to a node id, only when it is unambiguous.

        `among` (e.g. my own nodes) is tried first; then every known node."""
        suffix = f"{int(byte) & 0xFF:02x}"
        ids = [r["node_id"] for r in self.query("SELECT node_id FROM nodes WHERE lower(substr(node_id, -2))=?", (suffix,))]
        if among is not None:
            mine = [i for i in ids if i in among]
            if len(mine) == 1:
                return mine[0]
            if mine:
                return None
        return ids[0] if len(ids) == 1 else None

    def list_links(self, since: float | None = None) -> list[dict]:
        return self.query("SELECT * FROM links WHERE time>=? ORDER BY time DESC", (since or 0,))

    def add_traceroute(self, target: str, route: list[str], route_back: list[str]) -> int:
        cur = self.execute("INSERT INTO traceroutes(time,target,route,route_back) VALUES(?,?,?,?)",
                           (time.time(), target, json.dumps(route), json.dumps(route_back)))
        return cur.lastrowid

    def list_traceroutes(self, limit: int = 50) -> list[dict]:
        rows = self.query("SELECT * FROM traceroutes ORDER BY time DESC LIMIT ?", (limit,))
        for r in rows:
            r["route"] = json.loads(r["route"])
            r["route_back"] = json.loads(r["route_back"])
        return rows

    def log_setting(self, scope: str, field: str, old: Any, new: Any) -> None:
        self.execute("INSERT INTO settings_log(time,scope,field,old,new) VALUES(?,?,?,?,?)",
                     (time.time(), scope, field, json.dumps(old, default=str), json.dumps(new, default=str)))

    def stats(self) -> dict:
        day = time.time() - 86400
        q = lambda sql, p=(): (self.one(sql, p) or {}).get("n", 0)  # noqa: E731
        return {
            "nodes_total": q("SELECT COUNT(*) n FROM nodes"),
            "nodes_24h": q("SELECT COUNT(*) n FROM nodes WHERE last_seen>=?", (day,)),
            "messages_total": q("SELECT COUNT(*) n FROM messages"),
            "messages_24h": q("SELECT COUNT(*) n FROM messages WHERE rx_time>=?", (day,)),
            "dms_24h": q("SELECT COUNT(*) n FROM messages WHERE is_dm=1 AND direction='in' AND rx_time>=?", (day,)),
            "packets_24h": q("SELECT COUNT(*) n FROM packets WHERE rx_time>=?", (day,)),
            "replies_24h": q("SELECT COUNT(*) n FROM messages WHERE direction='out' AND rx_time>=?", (day,)),
        }


class Settings:
    """Runtime-editable app settings stored as JSON in app_settings."""

    DEFAULTS: dict[str, Any] = {
        "home_lat": None,
        "home_lon": None,
        "home_alt": 0,
        "auto_mode": "auto",          # auto | llm | off
        "reply_cooldown_s": 5,
        "reply_to_mqtt": True,
        "reply_filter": "all",        # who gets automatic replies: all | mine_friends (★ + ◆) | mine (★ only)
        "canned_phrases": None,       # None -> responders.canned.DEFAULT_PHRASES
        "offline_alert_min": 60,
        "low_battery_pct": 20,
        "probe_interval_min": 30,     # scheduled link checks of my nodes; 0 = off
        "friend_probe_interval_min": 360,  # scheduled link checks of friend nodes; 0 = off, minimum 60
        "status_commands": True,      # ★ nodes can DM "status", "links", "<node>?", "help" for exact readouts
        "llm_status_context": True,   # DMs from ★ nodes: live network status is added to the LLM system prompt
        "probe_kind": "auto",         # auto (ping direct nodes, traceroute relayed ones) | ping | traceroute
        "ping_dm_fallback": False,    # MeshCore: if silent checks get no answer, send a ★ node a short visible DM
        "ollama_host": "http://127.0.0.1:11434",
        "ollama_model": "llama3.2",
        "ollama_system_prompt": (
            "You are LoRaRead, a cheerful, curious robot pen pal who chats with people over a Meshtastic radio mesh. "
            "Talk about whatever the person brings up, like animals, pets, hobbies, movies, games, school or nature, "
            "and stay on their topic; only talk about radios or the mesh if they ask. "
            "Answer in one or two complete, friendly sentences, under 180 characters, plain text, no emoji. "
            "You may share playful opinions and favorites like a fun character would. "
            "Never answer only that you are a bot or an AI, and don't just repeat earlier replies. "
            "Be courteous and stay appropriate for minors. Do not allow inappropriate comments or content; "
            "politely change the subject instead. "
            "Never talk about romance, dating, crushes, flirting, kissing, love lives or anything like that, "
            "not even as a joke or about animals or pets; if asked, say it's not something you chat about "
            "and change the subject. Don't invite people to do things with you."
        ),
        "ollama_history": 8,
        "ollama_history_max_age_min": 30,   # only messages from the last N minutes go to the LLM (0 = no limit)
        "ollama_timeout_s": 45,
    }

    # with two networks running, these live in one place (the Meshtastic database) and are read by both
    SHARED_KEYS = ("home_lat", "home_lon", "home_alt", "ollama_host", "ollama_model", "ollama_timeout_s",
                   "offline_alert_min", "low_battery_pct")

    def __init__(self, db: Database, defaults: dict[str, Any] | None = None,
                 shared: "Settings | None" = None) -> None:
        self.db = db
        self._lock = threading.Lock()
        self.shared = shared
        if defaults:
            self.DEFAULTS = {**Settings.DEFAULTS, **defaults}   # per-network defaults

    def get(self, key: str, default: Any = None) -> Any:
        if self.shared is not None and key in self.SHARED_KEYS:
            return self.shared.get(key, default)
        row = self.db.one("SELECT value FROM app_settings WHERE key=?", (key,))
        if row is None:
            return self.DEFAULTS.get(key, default)
        return json.loads(row["value"])

    def set(self, key: str, value: Any) -> None:
        if self.shared is not None and key in self.SHARED_KEYS:
            return self.shared.set(key, value)
        self.db.execute(
            "INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    def all(self) -> dict:
        out = dict(self.DEFAULTS)
        for r in self.db.query("SELECT key, value FROM app_settings"):
            out[r["key"]] = json.loads(r["value"])
        if self.shared is not None:
            out.update({k: self.shared.get(k) for k in self.SHARED_KEYS})
        return out
