"""FastAPI app: REST API + live WebSocket + static single-page UI."""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .. import APP_NAME, __version__, radioconfig
from ..backends import NETWORK_NAMES
from ..exporters import FORMATS, export
from ..geo import bearing_deg, haversine_km, valid_pos
from ..responders.base import MAX_TEXT_BYTES
from ..responders.canned import DEFAULT_PHRASES
from ..responders.ollama import OllamaResponder

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
UI_FILES = ("index.html", "app.js", "style.css")


def ui_version() -> str:
    """Fingerprint of the web UI files. The page remembers the one it loaded with; when the server's differs,
    the dashboard tells the user to press Ctrl+F5."""
    h = hashlib.sha1()
    for name in UI_FILES:
        try:
            st = (STATIC / name).stat()
            h.update(f"{name}:{st.st_mtime_ns}:{st.st_size};".encode())
        except OSError:
            pass
    return h.hexdigest()[:12]

EDITABLE_SETTINGS = {
    "home_lat": (float, type(None)), "home_lon": (float, type(None)), "home_alt": (int, float),
    "reply_cooldown_s": (int, float), "reply_to_mqtt": (bool,), "reply_filter": (str,), "canned_phrases": (list, type(None)),
    "offline_alert_min": (int, float), "low_battery_pct": (int, float),
    "ollama_host": (str,), "ollama_model": (str,), "ollama_system_prompt": (str,),
    "ollama_history": (int,), "ollama_timeout_s": (int, float), "ollama_history_max_age_min": (int, float),
    "probe_interval_min": (int, float), "probe_kind": (str,), "friend_probe_interval_min": (int, float),
    "status_commands": (bool,), "llm_status_context": (bool,), "ping_dm_fallback": (bool,),
}


def _json_default(o: Any) -> Any:
    if isinstance(o, (bytes, bytearray)):
        return o.hex()
    return str(o)


# Which network a request is about: the browser sends X-LoRaRead-Net (or ?net=), set by the flip switch.
NET: contextvars.ContextVar[str | None] = contextvars.ContextVar("loraread_net", default=None)
STACK_ATTRS = {"db", "radio", "modes", "settings", "dispatcher", "probes", "netstatus", "home", "bus", "network"}


class _NetMiddleware:
    """Plain ASGI (not BaseHTTPMiddleware), so the context variable reaches the endpoint, sync or async."""

    def __init__(self, app, nets: Any) -> None:
        self.app, self.nets = app, nets

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        net = None
        for k, v in scope.get("headers") or []:
            if k == b"x-loraread-net":
                net = v.decode("latin-1").strip().lower()
        if net is None:
            from urllib.parse import parse_qs
            q = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("net")
            net = q[0].strip().lower() if q else None
        if net and scope["type"] == "http" and scope.get("path", "").startswith("/api/") and net not in self.nets():
            what = NETWORK_NAMES.get(net)
            msg = f"{what} is turned off in config.toml ([radio] networks)." if what else f"unknown network {net!r}"
            body = json.dumps({"error": msg}).encode()
            await send({"type": "http.response.start", "status": 404,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": body})
            return
        token = NET.set(net or None)
        try:
            await self.app(scope, receive, send)
        finally:
            NET.reset(token)


class _NetView:
    """core, as seen by one request: the per-network parts (database, radio, modes, settings...) come from the
    stack the request names; everything else from core itself. Works with a plain object too (tests)."""

    def __init__(self, core) -> None:
        self._core = core

    def stack(self, net: str | None = None):
        stacks = getattr(self._core, "stacks", None)
        if not stacks:
            return self._core
        net = net or NET.get()
        if net is None:
            return self._core.stack
        if net not in stacks:
            raise HTTPException(404, f"{NETWORK_NAMES.get(net, net)} is not running.")
        return stacks[net]

    def __getattr__(self, name: str):
        if name in STACK_ATTRS:
            return getattr(self.stack(), name)
        return getattr(self._core, name)


class _Current:
    """Looks up core.<name> on every use, for the network the current request is about."""

    def __init__(self, core, name: str) -> None:
        self._core, self._name = core, name

    def __getattr__(self, attr: str):
        return getattr(getattr(self._core, self._name), attr)


def create_app(core, hosts: list[str] | None = None, port: int | None = None) -> FastAPI:
    real = core
    core = _NetView(real)
    db, radio, modes, settings = (_Current(core, n) for n in ("db", "radio", "modes", "settings"))

    def stacks() -> dict:
        """network -> stack, for everything running (a plain test object counts as Meshtastic)."""
        return dict(getattr(real, "stacks", None) or {getattr(real.radio, "network", "meshtastic"): real})

    # ------------------------------------------------------------------ websocket hub
    clients: set[asyncio.Queue] = set()
    loop_holder: dict[str, asyncio.AbstractEventLoop] = {}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        loop_holder["loop"] = asyncio.get_running_loop()
        unsub = core.bus.subscribe(forward)
        try:
            yield
        finally:
            unsub()

    app = FastAPI(title=APP_NAME, version=__version__, docs_url="/api/docs", redoc_url=None, lifespan=lifespan)
    app.add_middleware(_NetMiddleware, nets=lambda: list(stacks()))

    def forward(evt: dict) -> None:
        loop = loop_holder.get("loop")
        if not loop or not clients:
            return
        payload = json.dumps(evt, default=_json_default)
        for q in list(clients):
            loop.call_soon_threadsafe(q.put_nowait, payload)

    @app.websocket("/ws")
    async def ws(sock: WebSocket) -> None:
        await sock.accept()
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        clients.add(q)
        await sock.send_text(json.dumps({"type": "hello", "data": status()}, default=_json_default))

        async def pump() -> None:
            while True:
                await sock.send_text(await q.get())

        task = asyncio.create_task(pump())
        try:
            while True:
                msg = json.loads(await sock.receive_text())
                if msg.get("type") == "touch":
                    st = stacks().get(msg.get("net") or "") or core.stack()
                    st.modes.touch()
        except (WebSocketDisconnect, RuntimeError, ValueError):
            pass
        finally:
            task.cancel()
            clients.discard(q)

    # ------------------------------------------------------------------ helpers
    def require_manual() -> None:
        if not modes.manual:
            raise HTTPException(409, "Switch to MANUAL mode to transmit or change radio settings.")
        modes.touch()

    def require_radio() -> None:
        if radio.state != "connected" or radio.iface is None:
            raise HTTPException(503, f"Radio not connected ({radio.state}).")

    async def radio_call(fn, timeout: float = 30, tx: bool = False):
        require_radio()
        fut = radio.submit(fn, tx=tx)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(fut), timeout)
        except asyncio.TimeoutError:
            raise HTTPException(504, "Radio did not respond in time.")
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(400, str(e))

    def enrich_node(n: dict, home, now: float, st=None) -> dict:
        st = st or core.stack()
        n = dict(n)
        n.pop("contact_json", None)          # radio-internal record
        if getattr(st.radio, "network", "meshtastic") == "meshcore":
            n["has_password"] = st.db.get_secret(n["node_id"]) is not None
        lat, lon = n.get("lat"), n.get("lon")
        if n.get("is_self") and not valid_pos(lat, lon) and home:
            n["lat"], n["lon"], n["pos_is_home"] = home[0], home[1], True
            lat, lon = home
        if home and valid_pos(lat, lon) and not n.get("is_self"):
            n["distance_km"] = round(haversine_km(home[0], home[1], lat, lon), 3)
            n["bearing_deg"] = round(bearing_deg(home[0], home[1], lat, lon))
        else:
            n["distance_km"] = None
        age = now - n["last_seen"] if n.get("last_seen") else None
        n["age_s"] = age
        off_min = float(st.settings.get("offline_alert_min") or 60)
        low = float(st.settings.get("low_battery_pct") or 20)
        alerts = []
        if n.get("is_mine") and not n.get("is_self"):
            if age is None or age > off_min * 60:
                alerts.append("offline")
            if n.get("battery") is not None and 0 < n["battery"] <= low:
                alerts.append("low_battery")
        n["alerts"] = alerts
        return n

    def network_brief(st) -> dict:
        """What the switch lamps and the Dashboard columns need about one network."""
        r = st.radio
        return {"network": getattr(r, "network", "meshtastic"), "radio": r.status(), "mode": st.modes.state(),
                "reply_filter": st.settings.get("reply_filter") or "all"}

    def status() -> dict:
        ports = getattr(real, "ports", None)
        return {
            "networks": {n: network_brief(st) for n, st in stacks().items()},
            "ports": ports.status() if hasattr(ports, "status") else None,
            "app": APP_NAME, "version": __version__, "radio": radio.status(), "mode": modes.state(),
            "stats": db.stats(), "home": core.home(), "hosts": hosts or [], "port": port,
            "gaps": db.list_gaps(10),
            "llm": core.dispatcher.llm.status() if hasattr(core, "dispatcher") else None,
            "max_text_bytes": getattr(radio, "max_text_bytes", MAX_TEXT_BYTES), "time": time.time(),
            "ui_version": ui_version(), "network": getattr(radio, "network", "meshtastic"),
            "capabilities": dict(getattr(radio, "capabilities", {})),
            "reply_filter": settings.get("reply_filter") or "all",
        }

    # ------------------------------------------------------------------ status / mode
    @app.get("/api/status")
    def api_status():
        return status()

    @app.post("/api/mode")
    def api_mode(body: dict = Body(...)):
        if "manual" in body:
            st = modes.enter_manual() if body["manual"] else modes.exit_manual("user")
        else:
            st = modes.state()
        if "auto_mode" in body:
            try:
                st = modes.set_auto_mode(body["auto_mode"])
            except ValueError as e:
                raise HTTPException(400, str(e))
        return st

    @app.post("/api/mode/touch")
    def api_touch():
        return modes.touch()

    # ------------------------------------------------------------------ messages
    @app.get("/api/conversations")
    def api_conversations():
        return db.conversations()

    @app.get("/api/messages")
    def api_messages(conv: str = "all", limit: int = Query(300, le=5000), search: str | None = None,
                     since: float | None = None, until: float | None = None):
        try:
            rows = db.conversation_messages(conv, radio.my_id, since=since, until=until, limit=limit, search=search)
        except ValueError as e:
            raise HTTPException(400, str(e))
        names: dict[str, str] = {}
        for r in rows:
            for k in ("from_id", "to_id"):
                nid = r.get(k)
                if nid and nid not in names:
                    names[nid] = db.node_name(nid)
            r["from_name"] = r.get("sender_name") or names.get(r["from_id"], r["from_id"])
            r["to_name"] = names.get(r["to_id"], r["to_id"])
        return rows

    @app.post("/api/send")
    def api_send(body: dict = Body(...)):
        require_manual()
        text = str(body.get("text", "")).strip()
        dest = body.get("dest") or "^all"
        channel = int(body.get("channel") or 0)
        try:
            msg_id = radio.send_text(text, dest=dest, channel=channel, source="manual")
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"id": msg_id}

    # ------------------------------------------------------------------ nodes / graph
    @app.get("/api/nodes")
    def api_nodes():
        home, now = core.home(), time.time()
        return [enrich_node(n, home, now) for n in db.list_nodes()]

    @app.get("/api/nodes/{node_id}")
    def api_node(node_id: str, hours: float = 72):
        n = db.get_node(node_id)
        if not n:
            raise HTTPException(404, "unknown node")
        since = time.time() - hours * 3600
        return {
            "node": enrich_node(n, core.home(), time.time()),
            "telemetry": db.telemetry_series(node_id, since),
            "positions": db.position_history(node_id),
            "messages": db.conversation_messages(f"dm:{node_id}", radio.my_id, limit=50),
            "links": db.query("SELECT * FROM links WHERE from_id=? OR to_id=?", (node_id, node_id)),
        }

    @app.post("/api/nodes/{node_id}/flags")
    def api_node_flags(node_id: str, body: dict = Body(...)):
        db.set_node_flags(node_id, is_mine=body.get("is_mine"), priority=body.get("priority"),
                          notes=body.get("notes"), is_friend=body.get("is_friend"))
        n = enrich_node(db.get_node(node_id), core.home(), time.time())
        core.bus.publish("node", n)
        return n

    @app.get("/api/graph")
    def api_graph(days: float = 7):
        home, now = core.home(), time.time()
        since = now - days * 86400
        nodes = {n["node_id"]: enrich_node(n, home, now) for n in db.list_nodes()
                 if (n.get("last_seen") or 0) >= since or n.get("is_self") or n.get("is_mine")
                 or n.get("is_friend")}
        pairs: dict[tuple[str, str], dict] = {}
        for l in db.list_links(since):
            a, b = sorted((l["from_id"], l["to_id"]))
            e = pairs.setdefault((a, b), {"source": a, "target": b, "sources": set(), "snr": None, "time": 0})
            e["sources"].add(l["source"])
            if l["snr"] is not None and (e["snr"] is None or l["snr"] > e["snr"]):
                e["snr"] = l["snr"]
            e["time"] = max(e["time"], l["time"] or 0)
            for nid in (a, b):
                if nid not in nodes:
                    n = db.get_node(nid)
                    nodes[nid] = enrich_node(n, home, now) if n else {"node_id": nid, "alerts": []}
        edges = []
        for e in pairs.values():
            na, nb = nodes.get(e["source"], {}), nodes.get(e["target"], {})
            if valid_pos(na.get("lat"), na.get("lon")) and valid_pos(nb.get("lat"), nb.get("lon")):
                e["distance_km"] = round(haversine_km(na["lat"], na["lon"], nb["lat"], nb["lon"]), 3)
            else:
                e["distance_km"] = None
            e["sources"] = sorted(e["sources"])
            edges.append(e)
        return {"nodes": list(nodes.values()), "edges": edges, "self": radio.my_id}

    @app.get("/api/gaps")
    def api_gaps(limit: int = 50):
        return db.list_gaps(limit)

    @app.get("/api/traceroutes")
    def api_traceroutes():
        return db.list_traceroutes()

    # ------------------------------------------------------------------ link checks (any mode)
    # Pings, traceroutes and position requests are diagnostics, not messages: they don't need manual mode
    # and never trigger auto-replies. Results arrive as 'probe' events and in /api/probes.
    def probes():
        p = getattr(core, "probes", None)
        if p is None:
            raise HTTPException(503, "link checks unavailable")
        return p

    def start_probe(body: dict, kind: str) -> dict:
        dest = body.get("dest")
        if not dest or dest == "^all":
            raise HTTPException(400, "choose a node")
        require_radio()
        if modes.manual:
            modes.touch()
        try:
            pid = probes().probe(dest, kind=kind, trigger="manual")
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"queued": True, "probe_id": pid,
                "note": "Result arrives as a 'probe' event (up to 2 min)."}

    @app.post("/api/ping")
    async def api_ping(body: dict = Body(...)):
        return start_probe(body, "ping")

    @app.post("/api/traceroute")
    async def api_traceroute(body: dict = Body(...)):
        return start_probe(body, "traceroute")

    @app.post("/api/probes/run")
    async def api_probes_run(body: dict = Body(default={})):
        require_radio()
        kind = body.get("kind")
        if kind not in (None, "auto", "ping", "traceroute"):
            raise HTTPException(400, "kind must be auto, ping or traceroute")
        group = body.get("group") or "mine"
        if group not in ("mine", "friends"):
            raise HTTPException(400, "group must be mine or friends")
        nodes = probes().run_all(kind=kind, trigger="manual", group=group)
        if not nodes:
            raise HTTPException(400, "No nodes marked as yours - star them on the Nodes tab." if group == "mine"
                                else "No friend nodes yet - mark them with ◆ on the Nodes tab.")
        return {"queued": nodes}

    @app.get("/api/probes")
    def api_probes(node: str | None = None, limit: int = 50):
        return probes().list(node, min(max(limit, 1), 500))

    @app.get("/api/probes/summary")
    def api_probes_summary(hours: float = 24):
        return {"nodes": probes().summary(hours), "state": probes().status(), "links": probes().mesh_links()}

    @app.post("/api/request_position")
    async def api_request_position(body: dict = Body(...)):
        require_radio()
        if modes.manual:
            modes.touch()
        if not radio.capabilities.get("request_position"):
            raise HTTPException(400, "This network has no position request.")
        radio.request_position(body["dest"])
        return {"queued": True}

    # ------------------------------------------------------------------ settings
    @app.get("/api/settings")
    def api_settings():
        s = settings.all()
        s["default_phrases"] = DEFAULT_PHRASES
        s["idle_timeout_s"] = modes.idle_timeout_s
        return s

    @app.post("/api/settings")
    def api_settings_save(body: dict = Body(...)):
        for k, v in body.items():
            if k not in EDITABLE_SETTINGS:
                continue
            types = EDITABLE_SETTINGS[k]
            if v == "" and type(None) in types:
                v = None
            if float in types and isinstance(v, (int, str)) and not isinstance(v, bool) and v is not None:
                try:
                    v = float(v)
                except ValueError:
                    raise HTTPException(400, f"{k}: not a number")
            if k in ("home_lat",) and v is not None and not -90 <= v <= 90:
                raise HTTPException(400, "home_lat out of range")
            if k in ("home_lon",) and v is not None and not -180 <= v <= 180:
                raise HTTPException(400, "home_lon out of range")
            if k == "reply_filter" and v not in ("all", "mine_friends", "mine"):
                raise HTTPException(400, "reply_filter must be all, mine_friends or mine")
            if k == "probe_kind" and v not in ("auto", "ping", "traceroute"):
                raise HTTPException(400, "probe_kind must be auto, ping or traceroute")
            if k == "probe_interval_min" and v is not None and (v < 0 or 0 < v < 5):
                raise HTTPException(400, "link-check interval must be 0 (off) or at least 5 minutes")
            if k == "friend_probe_interval_min" and v is not None and (v < 0 or 0 < v < 60):
                raise HTTPException(400, "friend check interval must be 0 (off) or at least 60 minutes")
            if k == "canned_phrases" and v is not None:
                v = [str(p).strip() for p in v if str(p).strip()]
                too_long = [p for p in v if len(p.encode()) > MAX_TEXT_BYTES]
                if too_long:
                    raise HTTPException(400, f"phrase too long: {too_long[0][:40]}...")
                v = v or None
            settings.set(k, v)
        core.bus.publish("settings", settings.all())
        return api_settings()

    # ------------------------------------------------------------------ desktop integration
    def require_local(request: Request) -> None:
        proxied = any(h in request.headers for h in ("tailscale-user-login", "x-forwarded-for", "forwarded"))
        if proxied or request.client is None or request.client.host not in ("127.0.0.1", "::1"):
            raise HTTPException(403, "Only allowed from this computer.")

    @app.get("/api/desktop")
    def api_desktop():
        from .. import desktop
        return {"autostart": desktop.autostart_enabled()}

    @app.post("/api/desktop")
    def api_desktop_set(request: Request, body: dict = Body(...)):
        require_local(request)
        from .. import desktop
        try:
            if "autostart" in body:
                desktop.enable_autostart() if body["autostart"] else desktop.disable_autostart()
            shortcut = str(desktop.create_desktop_shortcut()) if body.get("desktop_shortcut") else None
        except Exception as e:
            raise HTTPException(500, str(e))
        return {"autostart": desktop.autostart_enabled(), "shortcut": shortcut}

    @app.post("/api/shutdown")
    def api_shutdown(request: Request):
        require_local(request)
        server = getattr(app.state, "server", None)
        if server is None:
            raise HTTPException(500, "server handle unavailable")
        core.bus.publish("shutdown", {})
        threading.Timer(0.5, lambda: setattr(server, "should_exit", True)).start()
        return {"ok": True}

    @app.post("/api/radio/release")
    def api_radio_release(request: Request, body: dict = Body(default={})):
        """Free the USB serial ports for a firmware flasher (release=true), or reconnect (release=false).
        With two radios, both let go and LoRaRead stops asking ports what they run until Reconnect."""
        require_local(request)
        paused = bool(body.get("release", True))
        if hasattr(real, "release_ports"):
            states = real.release_ports(paused)
            return states.get(NET.get() or real.stack.network) or next(iter(states.values()))
        return radio.release(paused)

    @app.get("/api/overview")
    def api_overview(limit: int = Query(40, le=200)):
        """Dashboard: every network's status column, and one recent-message feed across them."""
        cols, feed, now = {}, [], time.time()
        for net, st in stacks().items():
            home = st.home()
            mine = [enrich_node(n, home, now, st) for n in st.db.list_nodes() if n.get("is_mine")]
            try:
                summary = st.probes.summary(24) if getattr(st, "probes", None) else {}
            except Exception:
                summary = {}
            cols[net] = {**network_brief(st), "name": NETWORK_NAMES.get(net, net), "stats": st.db.stats(),
                         "gaps": st.db.list_gaps(3), "mine": mine, "probes": summary,
                         "alerts": sum(len(n["alerts"]) for n in mine)}
            names: dict[str, str] = {}
            for r in st.db.conversation_messages("all", st.radio.my_id, limit=limit):
                for k in ("from_id", "to_id"):
                    nid = r.get(k)
                    if nid and nid not in names:
                        names[nid] = st.db.node_name(nid)
                r["from_name"] = r.get("sender_name") or names.get(r["from_id"], r["from_id"])
                r["to_name"] = names.get(r["to_id"], r["to_id"])
                r["net"] = net
                feed.append(r)
        feed.sort(key=lambda r: r.get("rx_time") or 0, reverse=True)
        return {"networks": cols, "messages": feed[:limit]}

    @app.get("/api/netstatus")
    def api_netstatus():
        """What ★ nodes can get: the LLM status block and the command replies (preview; nothing is sent)."""
        ns = getattr(core, "netstatus", None)
        if not ns:
            raise HTTPException(503, "network status unavailable")
        from ..netstatus import HELP
        return {"llm_block": ns.llm_block(), "status": ns.cmd_status(), "links": ns.cmd_links(), "help": HELP}

    @app.get("/api/llm/calls")
    def api_llm_calls(limit: int = 100, before: int | None = None):
        """LLM console: every Ollama call (request, response, outcome), oldest first."""
        disp = getattr(core, "dispatcher", None)
        if not disp or not getattr(disp, "llm_log", None):
            return []
        return disp.llm_log.list(min(max(limit, 1), 500), before)

    @app.get("/api/ollama/models")
    def api_ollama_models():
        try:
            return OllamaResponder.list_models(settings.get("ollama_host"))
        except Exception as e:
            raise HTTPException(502, f"Ollama not reachable: {e}")

    @app.post("/api/ollama/test")
    def api_ollama_test(body: dict = Body(default={})):
        """Ask the configured model for a reply to a sample DM (nothing is transmitted)."""
        from ..responders.base import ReplyContext
        llm = core.dispatcher.llm
        ctx = ReplyContext(peer_id="!test", peer_name="Test", text=body.get("text") or "Hey, are you there?",
                           max_bytes=getattr(radio, "max_text_bytes", MAX_TEXT_BYTES))
        meta = {"kind": "test"}
        ns = getattr(core, "netstatus", None)
        if ns and settings.get("llm_status_context") and body.get("with_status", True) and ns.is_network_question(ctx.text):
            ctx.system_extra = ns.llm_block(ctx.text)  # the owner is testing: show the model what a ★ node's DM would get
        text = llm.reply(ctx, meta)
        if getattr(core.dispatcher, "llm_log", None):
            core.dispatcher.llm_log.update(meta.get("call_id"), outcome="test")
        if not text:
            raise HTTPException(502, llm.last_error or "no reply")
        return {"reply": text, "model": llm.last_model, "latency_s": llm.last_latency_s,
                "bytes": len(text.encode())}

    # ------------------------------------------------------------------ MeshCore
    def require_network(name: str) -> None:
        if getattr(radio, "network", "meshtastic") != name:
            raise HTTPException(409, f"The connected radio is not running {name}.")

    async def mesh_call(fn, timeout: float = 60):
        require_network("meshcore")
        backend = core.radio
        return await radio_call(lambda _iface: fn(backend), timeout=timeout)

    def node_or_404(node_id: str) -> dict:
        n = db.get_node(node_id)
        if not n:
            raise HTTPException(404, "unknown node")
        return n

    def publish_node(node_id: str) -> dict:
        n = enrich_node(db.get_node(node_id), core.home(), time.time())
        core.bus.publish("node", n)
        return n

    # Approving a contact is an explicit click per node, so it does not need manual mode (which would pause
    # the automatic replies you are approving the node for).
    @app.post("/api/nodes/{node_id}/contact")
    async def api_contact(node_id: str, body: dict = Body(...)):
        node_or_404(node_id)
        action = body.get("action")
        if action not in ("add", "remove"):
            raise HTTPException(400, "action must be add or remove")
        await mesh_call(lambda r: (r.add_contact if action == "add" else r.remove_contact)(r.iface.mc, node_id))
        db.log_setting("contacts", action, None, db.node_name(node_id))
        return publish_node(node_id)

    @app.post("/api/nodes/{node_id}/password")
    def api_password(node_id: str, body: dict = Body(...)):
        """Save (or with null, forget) a repeater / room login. It is never sent back."""
        require_network("meshcore")
        if node_or_404(node_id).get("kind") not in ("repeater", "room", "sensor"):
            raise HTTPException(400, "only repeaters, rooms and sensors have logins")
        password = body.get("password")
        if password is not None and len(str(password).encode()) > 15:
            raise HTTPException(400, "password is at most 15 characters")
        db.set_secret(node_id, None if password is None else str(password))
        if password is not None and radio.state == "connected":
            core.radio.login_rooms()
        return publish_node(node_id)

    @app.get("/api/meshcore/radio")
    async def api_mc_radio():
        from ..backends.meshcore import config as mc
        return await mesh_call(mc.summary, timeout=15)

    @app.post("/api/meshcore/radio")
    async def api_mc_radio_set(body: dict = Body(...)):
        from ..backends.meshcore import config as mc
        require_manual()
        changes = dict(body.get("changes") or {})
        if body.get("position_from_home"):
            lat, lon = settings.get("home_lat"), settings.get("home_lon")
            if not valid_pos(lat, lon):
                raise HTTPException(400, "Set a valid home lat/lon in Settings first.")
            changes.update(lat=lat, lon=lon)
        applied = await mesh_call(lambda r: mc.apply(r, changes))
        for field, old, new in applied:
            db.log_setting("radio", field, old, new)
        new = {f: n for f, _, n in applied}
        if radio.my_id and ("name" in new or "position" in new):   # this radio's own row in the lists
            fields = {}
            if new.get("name"):
                fields.update(long_name=new["name"], short_name=new["name"][:16])
            if new.get("position"):
                fields.update(lat=new["position"][0], lon=new["position"][1], pos_time=time.time())
            if fields:
                db.upsert_node(radio.my_id, **fields)
                publish_node(radio.my_id)
        core.bus.publish("radio", radio.status())
        return {"applied": [{"field": f, "old": o, "new": n} for f, o, n in applied]}

    @app.post("/api/meshcore/channel")
    async def api_mc_channel(body: dict = Body(...)):
        from ..backends.meshcore import config as mc
        require_manual()
        index, name = int(body.get("index", 0)), str(body.get("name") or "")
        await mesh_call(lambda r: mc.set_channel(r, index, name, body.get("secret") or None))
        db.log_setting("channels", f"slot {index}", None, name or "(cleared)")
        return {"ok": True}

    @app.post("/api/meshcore/advert")
    async def api_mc_advert(body: dict = Body(default={})):
        from ..backends.meshcore import config as mc
        require_manual()
        await mesh_call(lambda r: mc.advert(r, bool(body.get("flood"))))
        return {"ok": True}

    # Discovering nodes is a diagnostic like a ping: it needs no manual mode. Adding repeaters as contacts and
    # announcing this radio only happen when the user ticks them for this scan.
    @app.get("/api/meshcore/discover")
    def api_discover_status():
        require_network("meshcore")
        return core.radio.discovery.status()

    @app.post("/api/meshcore/discover")
    def api_discover(body: dict = Body(default={})):
        from ..backends.meshcore.discover import DiscoveryBusy
        require_network("meshcore")
        require_radio()
        try:
            depth = int(body.get("depth", 2))
        except (TypeError, ValueError):
            raise HTTPException(400, "depth must be a number from 1 to 4")
        if modes.manual:
            modes.touch()
        try:
            return core.radio.discovery.start(depth=depth, advert=str(body.get("advert") or "none"),
                                              add_contacts=bool(body.get("add_contacts")),
                                              remote_scan=body.get("remote_scan", True) is not False)
        except DiscoveryBusy as e:
            raise HTTPException(409, str(e))
        except (RuntimeError, ValueError) as e:
            raise HTTPException(400, str(e))

    @app.post("/api/meshcore/discover/cancel")
    def api_discover_cancel():
        require_network("meshcore")
        return core.radio.discovery.cancel()

    @app.post("/api/meshcore/reboot")
    async def api_mc_reboot():
        from ..backends.meshcore import config as mc
        require_manual()
        await mesh_call(mc.reboot)
        return {"ok": True}

    # ------------------------------------------------------------------ set up a new MeshCore repeater (over USB)
    repeater_lock = threading.Lock()
    demo_repeater: dict = {}

    def repeater_job(request: Request, port: str, work):
        """Open a repeater's console on `port`, run work(console), close it. Never the base station's own port."""
        from ..backends.meshcore import repeater as rp

        require_local(request)           # it is plugged into this computer
        from ..radio import list_serial_ports
        demo = getattr(core.radio, "demo_ports", None)
        if port not in [p["device"] for p in (demo if demo is not None else list_serial_ports())]:
            raise HTTPException(400, "Choose one of the serial ports listed.")
        ports = getattr(real, "ports", None)
        if hasattr(ports, "owner"):
            if port in ports.owner:
                raise HTTPException(409, f"LoRaRead's {NETWORK_NAMES.get(ports.owner[port], '')} radio is using "
                                         "that port. Choose the repeater's port.")
        elif not (radio.state in ("paused", "disabled") or (radio.state == "connected" and radio.port != port)):
            raise HTTPException(409, "LoRaRead may be using that port. Press Release radio port first.")
        if not repeater_lock.acquire(blocking=False):
            raise HTTPException(409, "Already talking to the repeater.")
        hold = ports.hold(port) if hasattr(ports, "hold") else contextlib.nullcontext()
        hold.__enter__()                 # the radios don't probe ports while we talk to the repeater
        try:
            if demo is not None:         # demo mode: a pretend repeater
                state = demo_repeater.get("state")
                ser = rp.FakeRepeaterSerial(state)
                demo_repeater["state"] = ser.state
            else:
                ser = rp.open_serial(port)
            try:
                return work(rp.Console(ser))
            finally:
                ser.close()
        except HTTPException:
            raise
        except (rp.RepeaterError, ValueError, OSError) as e:
            raise HTTPException(400, str(e))
        finally:
            hold.__exit__(None, None, None)
            repeater_lock.release()

    @app.post("/api/repeater/read")
    def api_repeater_read(request: Request, body: dict = Body(...)):
        from ..backends.meshcore import repeater as rp
        return repeater_job(request, str(body.get("port") or ""), rp.read)

    @app.post("/api/repeater/apply")
    def api_repeater_apply(request: Request, body: dict = Body(...)):
        from ..backends.meshcore import repeater as rp
        require_local(request)
        require_manual()
        changes = body.get("changes") or {}
        applied = repeater_job(request, str(body.get("port") or ""), lambda c: rp.apply(c, changes))
        for field, old, new in applied:
            db.log_setting("repeater", field, old, new)
        return {"applied": [{"field": f, "old": o, "new": n} for f, o, n in applied],
                "rebooting": any(f == "radio" for f, _, _ in applied)}

    # ------------------------------------------------------------------ administer a repeater that is up (over the air)
    # Each request logs in with the saved admin password and sends console commands as CLI messages. One at a
    # time, on its own thread (a read is ~10 round trips), so the radio's send queue and auto-replies keep going.
    admin_lock = threading.Lock()
    admin_consoles: dict[str, Any] = {}
    ADMIN_FIELDS = ("name", "lat", "lon", "freq", "bw", "sf", "cr", "tx_power")

    def remote_admin(node_id: str, work):
        from ..backends.meshcore import admin as ad
        from ..backends.meshcore import repeater as rp
        from ..backends.meshcore.radio import MeshCoreError

        require_network("meshcore")
        require_radio()
        n = node_or_404(node_id)
        if not ad.is_admin_target(n):
            raise HTTPException(400, "Remote admin is for repeaters.")
        if n.get("contact_state") != "approved":
            raise HTTPException(400, "Add the repeater as a contact first (Nodes tab).")
        if db.get_secret(node_id) is None:
            raise HTTPException(400, "Save the repeater's admin password first.")
        if not admin_lock.acquire(blocking=False):
            raise HTTPException(409, "Already talking to a repeater over the air. Wait for it to finish.")
        try:
            backend = core.radio
            console = admin_consoles.get(node_id)
            if console is None or console.radio is not backend:
                console = admin_consoles[node_id] = ad.RemoteConsole(backend, node_id)
            return work(console)
        except HTTPException:
            raise
        except (rp.RepeaterError, MeshCoreError, ValueError) as e:
            raise HTTPException(400, str(e))
        finally:
            admin_lock.release()

    def remote_read(console) -> dict:
        from ..backends.meshcore import repeater as rp

        out = rp.read(console)
        for key, cmd in (("clock", "clock"), ("advert_interval", "get advert.interval")):
            try:                          # extras: older firmware may not know them
                out[key] = console.command(cmd).removeprefix(">").strip()
            except Exception:
                out[key] = None
        return out

    def log_repeater(node_id: str, applied) -> None:
        name = db.node_name(node_id)
        for field, old, new in applied:
            db.log_setting(f"repeater {name}", field, old, new)

    @app.get("/api/meshcore/repeaters/{node_id}/settings")
    def api_remote_read(node_id: str):
        """Read a repeater's settings over the air. Works in any mode: it changes nothing."""
        return remote_admin(node_id, remote_read)

    @app.post("/api/meshcore/repeaters/{node_id}/settings")
    def api_remote_apply(node_id: str, body: dict = Body(...)):
        from ..backends.meshcore import repeater as rp

        require_manual()
        raw = body.get("changes") or {}
        changes = {k: raw[k] for k in ADMIN_FIELDS if k in raw}
        interval = raw.get("advert_interval")
        if interval not in (None, ""):
            interval = int(interval)
            if interval != 0 and not 60 <= interval <= 240:
                raise HTTPException(400, "advert interval: 0 (off) or 60-240 minutes")

        def work(console):
            applied = rp.apply(console, changes)
            if interval not in (None, ""):
                old = console.get("advert.interval")
                if str(old) != str(interval):
                    console.command(f"set advert.interval {interval}")
                    applied.append(("advert_interval", old, interval))
            rebooting = any(f == "radio" for f, _, _ in applied)
            if not rebooting and any(f in ("name", "lat", "lon") for f, _, _ in applied):
                # a repeater doesn't advertise after a rename: ask it to, so the companion's contact (and so the name
                # every list shows) catches up now, not at its next scheduled advert
                try:
                    console.command("advert")
                except Exception:
                    log.info("the repeater did not confirm the advert after the change")
            return applied, rebooting, (None if rebooting else remote_read(console))

        applied, rebooting, after = remote_admin(node_id, work)
        log_repeater(node_id, applied)
        new = {f: n for f, _, n in applied}
        if new.get("name"):
            db.upsert_node(node_id, long_name=new["name"], short_name=new["name"][:16])
        if "lat" in new or "lon" in new:
            n = db.get_node(node_id) or {}
            db.upsert_node(node_id, lat=new.get("lat", n.get("lat")), lon=new.get("lon", n.get("lon")), pos_time=time.time())
        if new:
            publish_node(node_id)
        return {"applied": [{"field": f, "old": o, "new": n} for f, o, n in applied], "rebooting": rebooting,
                "settings": after}

    @app.post("/api/meshcore/repeaters/{node_id}/{action}")
    def api_remote_action(node_id: str, action: str, body: dict = Body(default={})):
        from ..backends.meshcore import repeater as rp

        if action not in ("reboot", "clock", "advert", "password"):
            raise HTTPException(404, "unknown action")
        require_manual()
        if action == "password":
            return remote_password(node_id, body)

        def work(console):
            if action == "reboot":
                console.reboot()
                return "rebooting"
            if action == "advert":
                return console.command("advert")
            try:
                return console.command(f"time {int(time.time())}")
            except rp.RepeaterError as e:
                if "backwards" in str(e):
                    return "its clock is already ahead of this computer's; left alone"
                raise

        reply = remote_admin(node_id, work)
        log_repeater(node_id, [(action, None, "sent")])
        return {"ok": True, "reply": reply}

    def remote_password(node_id: str, body: dict) -> dict:
        """Change the admin or guest password. Typed twice and confirmed; never logged or sent back."""
        from ..backends.meshcore import repeater as rp

        which = body.get("which")
        if which not in ("admin", "guest"):
            raise HTTPException(400, "which must be admin or guest")
        password, confirm = str(body.get("password") or ""), str(body.get("confirm") or "")
        if not body.get("understood"):
            raise HTTPException(400, "Tick the box: a mistyped admin password locks you out of the repeater.")
        if password != confirm:
            raise HTTPException(400, "The two passwords don't match.")
        try:
            rp.validate({f"{which}_password": password})
        except ValueError as e:
            raise HTTPException(400, str(e))
        if which == "guest" and password == db.get_secret(node_id):
            raise HTTPException(400, "The guest password must differ from the admin password.")

        def work(console):
            if which == "admin":
                console.command(f"password {password}")
                db.set_secret(node_id, password)        # the repeater took it: from now on this is the login
                try:
                    asyncio.run_coroutine_threadsafe(console.login(), core.radio._ensure_loop()).result(60)
                    return True
                except Exception:
                    return False
            console.command(f"set guest.password {password}")
            return True

        verified = remote_admin(node_id, work)
        log_repeater(node_id, [(f"{which}_password", "********", "changed")])
        return {"ok": True, "verified": verified}

    # ------------------------------------------------------------------ export
    @app.get("/api/export")
    def api_export(conv: str = "all", fmt: str = "md", since: float | None = None, until: float | None = None):
        if fmt not in FORMATS:
            raise HTTPException(400, f"fmt must be one of {FORMATS}")
        try:
            path = export(db, conv, fmt, core.export_dir, radio.my_id, since, until)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return FileResponse(path, filename=path.name)

    # ------------------------------------------------------------------ radio config (USB)
    @app.get("/api/ports")
    def api_ports():
        from ..radio import list_serial_ports
        demo = getattr(radio, "demo_ports", None)   # demo mode: simulated ports, not this computer's
        return demo if demo is not None else list_serial_ports()

    @app.get("/api/radio/config")
    async def api_radio_config():
        require_network("meshtastic")
        return await radio_call(radioconfig.describe, timeout=15)

    @app.post("/api/radio/config")
    async def api_radio_config_set(body: dict = Body(...)):
        require_network("meshtastic")
        require_manual()
        scope, section, changes = body.get("scope"), body.get("section"), body.get("changes") or {}
        applied = await radio_call(lambda i: radioconfig.set_fields(i, scope, section, changes))
        for field, old, new in applied:
            db.log_setting(f"{scope}.{section}", field, old, new)
        core.bus.publish("radio_config", {"section": section, "applied": [a[0] for a in applied]})
        core.bus.publish("radio", radio.status())
        return {"applied": [{"field": f, "old": o, "new": n} for f, o, n in applied],
                "note": "Some changes (region, preset, role) make the radio reboot; it will reconnect automatically."}

    @app.get("/api/radio/setup")
    async def api_radio_setup():
        require_network("meshtastic")
        return await radio_call(radioconfig.setup_summary, timeout=15)

    @app.post("/api/radio/setup")
    async def api_radio_setup_apply(body: dict = Body(...)):
        require_network("meshtastic")
        require_manual()
        changes = body.get("changes") or {}
        applied = await radio_call(lambda i: radioconfig.apply_setup(
            i, changes, body.get("long_name"), body.get("short_name")), timeout=45)
        for field, old, new in applied:
            db.log_setting("setup", field, old, new)
        fixed = None
        if body.get("fixed_position_from_home"):
            lat, lon = settings.get("home_lat"), settings.get("home_lon")
            if not valid_pos(lat, lon):
                raise HTTPException(400, "Settings were saved, but no home position is set for the fixed position.")
            await radio_call(lambda i: radioconfig.set_fixed_position(i, float(lat), float(lon),
                                                                      int(settings.get("home_alt") or 0)))
            db.log_setting("position", "fixed", None, [lat, lon])
            fixed = [lat, lon]
        core.bus.publish("radio", radio.status())
        reboot = any(f.split(".")[0] in ("lora", "device", "bluetooth", "network") for f, _, _ in applied)
        return {"applied": [{"field": f, "old": o, "new": n} for f, o, n in applied], "fixed_position": fixed,
                "reboot_expected": reboot}

    @app.get("/api/radio/channels")
    async def api_channels():
        require_network("meshtastic")
        chans = await radio_call(radioconfig.channels, timeout=10)
        url = await radio_call(radioconfig.channel_url, timeout=10)
        return {"channels": chans, "url": url}

    @app.post("/api/radio/channel_url")
    async def api_channel_url(body: dict = Body(...)):
        require_network("meshtastic")
        require_manual()
        url = body.get("url", "").strip()
        await radio_call(lambda i: radioconfig.set_channel_url(i, url, bool(body.get("add_only"))))
        db.log_setting("channels", "url", None, url)
        return {"ok": True}

    @app.post("/api/radio/owner")
    async def api_owner(body: dict = Body(...)):
        require_network("meshtastic")
        require_manual()
        await radio_call(lambda i: radioconfig.set_owner(i, body.get("long_name"), body.get("short_name")))
        db.log_setting("owner", "name", None, body)
        return {"ok": True}

    @app.post("/api/radio/fixed_position")
    async def api_fixed_position(body: dict = Body(...)):
        require_network("meshtastic")
        require_manual()
        if body.get("remove"):
            await radio_call(radioconfig.remove_fixed_position)
            db.log_setting("position", "fixed", None, "removed")
            return {"ok": True}
        lat = body.get("lat", settings.get("home_lat"))
        lon = body.get("lon", settings.get("home_lon"))
        alt = body.get("alt", settings.get("home_alt") or 0)
        if not valid_pos(lat, lon):
            raise HTTPException(400, "Set a valid home lat/lon first.")
        await radio_call(lambda i: radioconfig.set_fixed_position(i, float(lat), float(lon), int(alt or 0)))
        db.log_setting("position", "fixed", None, [lat, lon, alt])
        return {"ok": True}

    @app.post("/api/radio/reboot")
    async def api_reboot():
        require_network("meshtastic")
        require_manual()
        await radio_call(lambda i: radioconfig.reboot(i, 5))
        return {"ok": True}

    @app.get("/api/radio/settings_log")
    def api_settings_log():
        return db.query("SELECT * FROM settings_log ORDER BY time DESC LIMIT 100")

    # ------------------------------------------------------------------ static UI
    # Without Cache-Control, browsers (notably the Edge --app window) heuristically reuse old app.js/style.css for
    # hours after an update. "no-cache" makes them revalidate every load; unchanged files cost only a 304.
    @app.middleware("http")
    async def revalidate_ui(request: Request, call_next):
        resp = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/")
    def index():
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(html.replace("__UI_VERSION__", ui_version()))

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():  # browsers ask for it at the root even with <link rel="icon">
        return FileResponse(STATIC / "favicon.ico", media_type="image/x-icon")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.exception_handler(HTTPException)
    async def http_exc(_, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    return app
