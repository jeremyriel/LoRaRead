"""Live network health, built only from LoRaRead's own data, for two consumers:

* status commands - a ★ node DMs "status", "links", "<node>?" or "help" and gets an exact, app-generated reply
  (no LLM, so nothing can be made up). Fits the 200-byte radio limit.
* the LLM - for DMs from ★ nodes, a compact status block is added to the system prompt so conversation about the
  network is grounded in real numbers.

Only ★ (is_mine) senders ever receive this data; anyone else on the mesh gets normal replies.
The 0-5 signal rule mirrors the web UI (app.js signalOf): a node's signal is its WEAKEST HOP to/from the base station.
"""
from __future__ import annotations

import re
import time
from typing import Any

from .responders.base import MAX_TEXT_BYTES, truncate_bytes

SNR_FLOOR = {"SHORT_TURBO": -7.5, "SHORT_FAST": -7.5, "SHORT_SLOW": -10, "MEDIUM_FAST": -12.5, "MEDIUM_SLOW": -15,
             "LONG_FAST": -17.5, "LONG_MODERATE": -17.5, "LONG_TURBO": -17.5, "LONG_SLOW": -20, "VERY_LONG_SLOW": -20,
             # MeshCore reports radio settings, not preset names: the floor follows the spreading factor
             "SF5": -2.5, "SF6": -5, "SF7": -7.5, "SF8": -10, "SF9": -12.5, "SF10": -15, "SF11": -17.5, "SF12": -20}
WORDS = ["no answer", "very weak", "weak", "fair", "good", "excellent"]
HELP = "Cmds (my nodes only): status | links | <node>? e.g. r2? | help"


def snr_level(snr: float | None, preset: str | None) -> int | None:
    if snr is None:
        return None
    f = SNR_FLOOR.get(preset or "", -17.5)
    return 5 if snr >= f + 22.5 else 4 if snr >= f + 17.5 else 3 if snr >= f + 12.5 else 2 if snr >= f + 7.5 else 1


def rssi_level(r: float | None) -> int | None:
    if r is None:
        return None
    return 5 if r >= -100 else 4 if r >= -110 else 3 if r >= -118 else 2 if r >= -125 else 1


def _ok(p: dict | None) -> bool:
    return bool(p) and p.get("status") in ("ok", "reached")


def _direct(route: dict | None) -> bool:
    return bool(route) and len(route.get("route") or []) == 2 and len(route.get("route_back") or []) <= 2


def signal_of(last: dict | None, trace: dict | None, relayed: bool, preset: str | None, my_id: str | None) -> dict | None:
    """Same rule as the web UI: weakest hop of the last finished check. A ping only measures the way into the base station, so the
    hops from the node's last good traceroute count too (for a node heard directly, only a direct traceroute).
    Level 0 = the last check got no answer."""
    if not last:
        return None
    if not _ok(last):
        return {"level": 0, "probe": last}
    cands = []
    if last.get("kind") == "traceroute":
        cands.append({"snr": last.get("snr"), "rssi": None, "from": last.get("weak_from"), "to": last.get("weak_to"),
                      "src": last})
    else:
        cands.append({"snr": last.get("snr"), "rssi": last.get("rssi"),
                      "from": None if last.get("hops") else last.get("node_id"), "to": my_id, "src": last,
                      "last_hop": bool(last.get("hops"))})
        if trace and trace.get("snr") is not None and (relayed or last.get("hops") or _direct(trace.get("route"))):
            cands.append({"snr": trace["snr"], "rssi": None, "from": trace.get("weak_from"), "to": trace.get("weak_to"),
                          "src": trace})

    def lv(c: dict) -> int:
        a, b = snr_level(c["snr"], preset), rssi_level(c["rssi"])
        return 3 if a is None and b is None else min(a if a is not None else 5, b if b is not None else 5)

    w = min(cands, key=lambda c: (lv(c), c["snr"] if c["snr"] is not None else 99))
    return {"level": lv(w), "snr": w["snr"], "rssi": w["rssi"], "from": w["from"], "to": w["to"],
            "last_hop": w.get("last_hop", False), "src": w["src"], "probe": last}


def age(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    s = max(0, int(seconds))
    return f"{s}s" if s < 60 else f"{s // 60}m" if s < 3600 else f"{s // 3600}h" if s < 86400 else f"{s // 86400}d"


class NetworkStatus:
    def __init__(self, db, radio, probes, settings, clock=time.time) -> None:
        self.db, self.radio, self.probes, self.settings, self.clock = db, radio, probes, settings, clock

    @property
    def max_bytes(self) -> int:
        return getattr(self.radio, "max_text_bytes", MAX_TEXT_BYTES)

    # ---- who may see it ----------------------------------------------------
    def is_mine(self, node_id: str | None) -> bool:
        n = self.db.get_node(node_id) if node_id else None
        return bool(n and n.get("is_mine") and not n.get("is_self"))

    # ---- data ----------------------------------------------------------------
    def _short(self, node_id: str | None) -> str:
        if not node_id:
            return "?"
        n = self.db.get_node(node_id) or {}
        return n.get("short_name") or n.get("long_name") or node_id[-4:]

    def snapshot(self) -> dict:
        now = self.clock()
        rs = self.radio.status() if self.radio else {}
        preset, my_id = rs.get("modem_preset"), rs.get("my_id")
        summary = self.probes.summary() if self.probes else {}
        nodes = []
        for n in self.db.query("SELECT * FROM nodes WHERE is_mine=1 AND is_self=0 ORDER BY priority DESC, long_name"):
            sm = summary.get(n["node_id"], {})
            sg = signal_of(sm.get("last_done"), sm.get("last_trace"), bool(n.get("hops_away")), preset, my_id)
            last = sm.get("last_done")
            nodes.append({
                "id": n["node_id"], "name": n.get("long_name") or n["node_id"], "short": self._short(n["node_id"]),
                "heard_s": now - n["last_seen"] if n.get("last_seen") else None, "hops": n.get("hops_away"),
                "battery": n.get("battery"), "voltage": n.get("voltage"),
                "signal": sg, "check": last, "check_s": now - (last.get("done_time") or last["time"]) if last else None,
                "ok_24h": sm.get("ok", 0), "total_24h": sm.get("total", 0), "avg_rtt": sm.get("avg_rtt_s"),
            })
        links = []
        for l in (self.probes.mesh_links() if self.probes else []):
            if not (l.get("a_to_b") or l.get("b_to_a")):
                continue  # only relay / neighbor-info evidence, no traceroute SNR to report
            dirs = [d for d in (l.get("a_to_b"), l.get("b_to_a")) if d and d.get("snr") is not None]
            lv = 0 if l.get("down_since") else (min(snr_level(d["snr"], preset) for d in dirs) if dirs else None)
            links.append({"a": self._short(l["a"]), "b": self._short(l["b"]),
                          "ab": (l.get("a_to_b") or {}).get("snr"), "ba": (l.get("b_to_a") or {}).get("snr"),
                          "level": lv, "down_s": now - l["down_since"] if l.get("down_since") else None,
                          "measured_s": now - max(d["time"] for d in (l.get("a_to_b"), l.get("b_to_a")) if d)})
        gaps = [g for g in self.db.list_gaps(20) if g["end"] >= now - 86400]
        return {"time": now, "radio": {"state": rs.get("state"), "name": rs.get("long_name"),
                                       "short": rs.get("short_name"), "preset": preset, "region": rs.get("region"),
                                       "last_rx_s": now - rs["last_rx"] if rs.get("last_rx") else None},
                "gaps_24h": len(gaps), "gap_s_24h": sum(g["end"] - g["start"] for g in gaps),
                "nodes": nodes, "links": links}

    # ---- text for the LLM ------------------------------------------------------
    def _sig_text(self, sg: dict | None, long: bool = True) -> str:
        if not sg:
            return "never checked"
        p = sg["probe"]
        if not sg["level"]:
            return f"NO ANSWER to last {p.get('kind')}"
        parts = []
        if sg.get("snr") is not None:
            parts.append(f"SNR {sg['snr']:.1f} dB")
        if sg.get("rssi") is not None:
            parts.append(f"RSSI {sg['rssi']} dBm")
        hop = (f"last hop into {self._short(sg['to'])}" if sg.get("last_hop")
               else f"{self._short(sg['from'])}->{self._short(sg['to'])}" if sg.get("from") else "")
        return f"signal {sg['level']}/5 {WORDS[sg['level']]}" + (f" ({', '.join(parts)}{', weakest hop ' + hop if hop and long else ''})" if parts else "")

    # words that make a DM "about the network" (or it names one of my nodes)
    NET_WORDS = re.compile(r"\b(status|health|signal|snr|rssi|batt\w*|power|link\w*|hops?|reach\w*|online|offline|"
                           r"down|hear\w*|heard|nodes?|network|mesh|relay\w*|range|ping\w*|trace\w*|"
                           r"connect\w*|radio|base|coverage|gap\w*)\b", re.I)

    def is_network_question(self, text: str) -> bool:
        """Only these DMs get the status block, so ordinary chat stays fast (~2 s instead of ~4 s)."""
        t = text or ""
        if self.NET_WORDS.search(t):
            return True
        return any(self.find_node(w) for w in re.findall(r"[A-Za-z0-9_!]{2,}", t))

    def mentioned_nodes(self, text: str) -> list[str]:
        """My nodes named in a message ("r2", "RLY2", "Relay_r2", ...), in order, without duplicates."""
        out: list[str] = []
        for w in re.findall(r"[A-Za-z0-9_!]{2,}", text or ""):
            nid = self.find_node(w)
            if nid and nid not in out:
                out.append(nid)
        return out

    def llm_block(self, text: str = "") -> str:
        """Compact on purpose: a 1B model reads ~100 tokens/s here and mixes nodes up in long, number-heavy text.
        One line per node, starting with REACHABLE / NOT REACHABLE. If the DM names specific nodes, only those
        nodes' lines (and their links) are included - with all five listed, the 1B model answered about the wrong one."""
        s = self.snapshot()
        focus = self.mentioned_nodes(text)
        r = s["radio"]
        base = r["short"] or "base"
        lines = [f"NETWORK STATUS (live from LoRaRead, {time.strftime('%H:%M', time.localtime(s['time']))}). "
                 f"Base station {base}: radio {r['state']}"
                 + (f", {s['gaps_24h']} coverage gap(s) in 24h" if s["gaps_24h"] else "") + "."]
        # the model is poor at aggregating, so spell the overall picture out first
        bad = [n["short"] for n in s["nodes"] if n["signal"] and not n["signal"]["level"]]
        weak = [n["short"] for n in s["nodes"] if n["signal"] and 0 < n["signal"]["level"] <= 2]
        good = len(s["nodes"]) - len(bad) - sum(1 for n in s["nodes"] if not n["signal"])
        summary = f"Summary: {good} of {len(s['nodes'])} of my nodes reachable."
        summary += f" NOT reachable: {', '.join(bad)}." if bad else " All checked nodes are reachable."
        if weak:
            summary += f" Weak signal: {', '.join(weak)}."
        if s["links"] and any(l["down_s"] is not None for l in s["links"]):
            summary += " Some links are DOWN (see below)."
        lines.append(summary)
        shown = [n for n in s["nodes"] if n["id"] in focus] if focus else s["nodes"]
        if focus:
            names = {n["id"]: n for n in s["nodes"]}
            lines.append("The question is about: " + ", ".join(
                f"{names[i]['short']} ({names[i]['name']})" for i in focus if i in names) + ".")
        for n in shown:
            sg, chk = n["signal"], n["check"]
            if not sg:
                state = "NOT CHECKED YET"
            elif not sg["level"]:
                state = f"NOT REACHABLE (no answer {age(n['check_s'])} ago)"
            else:
                state = f"REACHABLE, signal {sg['level']}/5 {WORDS[sg['level']]}"
                if sg["level"] <= 2 and sg.get("snr") is not None and sg.get("from"):
                    state += f" (weak link {self._short(sg['from'])}->{self._short(sg['to'])} {sg['snr']:.0f} dB)"
            extra = [f"heard {age(n['heard_s'])} ago"]
            if n["hops"]:
                extra.append(f"{n['hops']} hop(s) away")
            if n["battery"] is not None:
                extra.append("on power" if n["battery"] > 100 else f"battery {n['battery']}%")
            name = n["name"] if n["name"] == n["short"] else f"{n['short']} ({n['name']})"
            lines.append(f"{name}: {state}; " + ", ".join(extra) + ".")
        shorts = {n["short"] for n in shown} | ({r["short"]} if not focus else set())
        for l in s["links"]:
            if focus and not ({l["a"], l["b"]} & shorts):
                continue
            if l["down_s"] is not None:
                lines.append(f"Link {l['a']}-{l['b']}: DOWN (last measured {l['ab']:.0f}/{l['ba']:.0f} dB).")
            elif l["level"] is not None and l["level"] <= 2:
                lines.append(f"Link {l['a']}-{l['b']}: weak, {l['level']}/5.")
        lines.append("Answer network questions only from these lines; if it isn't listed, say you don't know.")
        return "\n".join(lines)

    @staticmethod
    def _db(v: float | None) -> str:
        return "?" if v is None else f"{v:.1f}"

    # ---- radio-sized command replies (<= 200 bytes, ASCII) ----------------------
    def cmd_status(self) -> str:
        s = self.snapshot()
        r = s["radio"]
        head = f"{r['short'] or 'Base'} {'ok' if r['state'] == 'connected' else r['state']}"
        if s["gaps_24h"]:
            head += f", {s['gaps_24h']} gap(s) 24h"
        items = []
        for n in s["nodes"]:
            sg = n["signal"]
            lvl = "?" if not sg else ("X" if not sg["level"] else f"{sg['level']}/5")
            items.append(f"{n['short']} {lvl} {age(n['heard_s'])}")
        return truncate_bytes(f"{head}. " + " | ".join(items) + " (sig, heard)", self.max_bytes)

    def cmd_links(self) -> str:
        s = self.snapshot()
        if not s["links"]:
            return "No links measured yet (needs a traceroute)."
        return truncate_bytes(" | ".join(
            f"{l['a']}-{l['b']} " + (f"DOWN {age(l['down_s'])}" if l["down_s"] is not None
                                     else f"{l['level']}/5" if l["level"] is not None else "?")
            + f" {self._db(l['ab'])}/{self._db(l['ba'])}dB" for l in s["links"]), self.max_bytes)

    def cmd_node(self, node_id: str) -> str:
        s = self.snapshot()
        n = next((x for x in s["nodes"] if x["id"] == node_id), None)
        if not n:
            return "Not one of my nodes."
        sg, chk = n["signal"], n["check"]
        if not sg:
            first = f"{n['short']}: never checked"
        elif not sg["level"]:
            first = f"{n['short']}: NO ANSWER ({chk['kind']} {age(n['check_s'])} ago)"
        else:
            first = f"{n['short']}: {sg['level']}/5 ({chk['kind']} {age(n['check_s'])} ago)"
        bits = [first, f"heard {age(n['heard_s'])} ago" + (", direct" if n["hops"] == 0 else f", {n['hops']} hop" if n["hops"] else "")]
        if sg and sg.get("level") and sg.get("snr") is not None:
            hop = ("last hop" if sg.get("last_hop")
                   else f"{self._short(sg['from'])}>{self._short(sg['to'])}" if sg.get("from") else "")
            bits.append(f"weakest {hop} {sg['snr']:.1f}dB" if hop else f"SNR {sg['snr']:.1f}dB")
        if n["battery"] is not None:
            bits.append("pwr" if n["battery"] > 100 else f"batt {n['battery']}%")
        if n["total_24h"]:
            bits.append(f"{n['ok_24h']}/{n['total_24h']} ok 24h")
        return truncate_bytes(". ".join(bits), self.max_bytes)

    # ---- command parsing ------------------------------------------------------------
    def find_node(self, q: str) -> str | None:
        q = q.strip().lower().lstrip("@!")
        if len(q) < 2:
            return None
        rows = self.db.query("SELECT node_id, long_name, short_name FROM nodes WHERE is_mine=1 AND is_self=0")
        exact = [r["node_id"] for r in rows if q in ((r["short_name"] or "").lower(), (r["long_name"] or "").lower(),
                                                     r["node_id"].lower(), r["node_id"].lower().lstrip("!"))]
        if len(exact) == 1:
            return exact[0]
        # "r2" -> "Relay_r2" / "RLY2": a name that ends with the query
        tail = [r["node_id"] for r in rows if any((x or "").lower().endswith(q) for x in (r["long_name"], r["short_name"]))]
        return tail[0] if len(tail) == 1 else None

    def command_reply(self, text: str) -> str | None:
        """Exact reply for a status command, or None if the text isn't one (then normal chat handles it)."""
        t = (text or "").strip()
        low = re.sub(r"^[!/]\s*", "", t.lower()).strip().rstrip(".!")
        if low in ("status", "health", "net", "network", "net status"):
            return self.cmd_status()
        if low in ("links", "link"):
            return self.cmd_links()
        if low in ("help", "commands", "cmds", "cmd"):
            return HELP
        m = re.fullmatch(r"(?:status|health|check)\s+(.+)", low)
        if m:
            nid = self.find_node(m.group(1).rstrip("?"))
            if nid:
                return self.cmd_node(nid)
            mine = [r["short_name"] or r["long_name"] for r in
                    self.db.query("SELECT short_name, long_name FROM nodes WHERE is_mine=1 AND is_self=0")]
            return truncate_bytes(f"Unknown node '{m.group(1)}'. Mine: {', '.join(x for x in mine if x)}", self.max_bytes)
        if low.endswith("?"):
            nid = self.find_node(low[:-1])
            if nid:  # only when the whole message is a node name - "how are you?" stays normal chat
                return self.cmd_node(nid)
        return None
