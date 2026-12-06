"""Log of every LLM (Ollama) call: what was sent, what came back, and what was transmitted.

Shown live in the web UI's "LLM" console tab ('llm_call' events) and kept in the llm_calls table
(the newest KEEP rows). A call goes  running -> ok | error, and the dispatcher then records the outcome:
  sent              the LLM reply was transmitted to the DM sender
  canned_fallback   the LLM failed, a canned phrase was sent instead
  skipped:<mode>    manual / log-only mode was switched on while the LLM was thinking - nothing sent
  test              a Settings-page test (never transmitted)
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

KEEP = 500

SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_calls(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time REAL, done_time REAL,
    kind TEXT,                 -- dm | test
    peer_id TEXT, msg_id INTEGER, prompt TEXT,
    host TEXT, model TEXT,
    request TEXT,              -- JSON: messages + options sent to /api/chat
    status TEXT,               -- running | ok | error
    http_status INTEGER, latency_s REAL,
    response TEXT,             -- the model's raw text
    reply TEXT,                -- after trimming to the radio limit
    stats TEXT,                -- JSON: Ollama timings / token counts
    error TEXT,
    outcome TEXT, sent_text TEXT, sent_msg_id INTEGER
);
CREATE INDEX IF NOT EXISTS ix_llm_time ON llm_calls(time);
"""


class LlmLog:
    def __init__(self, db, bus=None) -> None:
        self.db, self.bus = db, bus
        self._lock = threading.Lock()
        with db._lock:
            db._conn.executescript(SCHEMA)
        db.execute("UPDATE llm_calls SET status='error', error='interrupted by a LoRaRead restart' "
                   "WHERE status='running'")

    def start(self, *, kind: str, peer_id: str | None, msg_id: int | None, prompt: str, host: str,
              model: str | None, request: dict) -> int:
        cur = self.db.execute(
            "INSERT INTO llm_calls(time,kind,peer_id,msg_id,prompt,host,model,request,status) "
            "VALUES(?,?,?,?,?,?,?,?,'running')",
            (time.time(), kind, peer_id, msg_id, prompt, host, model, json.dumps(request)))
        cid = cur.lastrowid
        with self._lock:  # prune old rows now and then
            if cid % 50 == 0:
                self.db.execute("DELETE FROM llm_calls WHERE id <= ?", (cid - KEEP,))
        self._publish(cid)
        return cid

    def update(self, cid: int | None, **fields: Any) -> None:
        if not cid:
            return
        if "stats" in fields and not isinstance(fields["stats"], (str, type(None))):
            fields["stats"] = json.dumps(fields["stats"])
        if "request" in fields and not isinstance(fields["request"], (str, type(None))):
            fields["request"] = json.dumps(fields["request"])
        cols = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE llm_calls SET {cols} WHERE id=?", (*fields.values(), cid))
        self._publish(cid)

    def list(self, limit: int = 100, before: int | None = None) -> list[dict]:
        if before:
            rows = self.db.query("SELECT * FROM llm_calls WHERE id<? ORDER BY id DESC LIMIT ?", (before, limit))
        else:
            rows = self.db.query("SELECT * FROM llm_calls ORDER BY id DESC LIMIT ?", (limit,))
        rows.reverse()  # oldest first, like a console
        out = []
        for r in rows:
            r = _decode(r)
            r["peer_name"] = self.db.node_name(r["peer_id"]) if r.get("peer_id") else None
            out.append(r)
        return out

    def _publish(self, cid: int) -> None:
        if not self.bus:
            return
        row = self.db.one("SELECT * FROM llm_calls WHERE id=?", (cid,))
        if row:
            row = _decode(row)
            row["peer_name"] = self.db.node_name(row["peer_id"]) if row.get("peer_id") else None
            self.bus.publish("llm_call", row)


def _decode(row: dict) -> dict:
    row = dict(row)
    for k in ("request", "stats"):
        if row.get(k):
            try:
                row[k] = json.loads(row[k])
            except ValueError:
                pass
    return row
