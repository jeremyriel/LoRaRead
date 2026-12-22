"""USB serial connection to a MeshCore companion radio.

The `meshcore` library is asyncio; LoRaRead is threaded. The library runs on its own event loop thread and
`_run()` calls into it. Never call `_run()` from that loop thread (the event callbacks run there).
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import random
import threading
import time
from typing import Any

from ...db import Database
from ...events import EventBus
from ..base import RadioBackend
from .processor import MeshCoreProcessor, node_id_of

log = logging.getLogger(__name__)

MAX_TEXT = 133                    # MeshCore's documented message limit
ROOM_LOGIN_EVERY_S = 900
DM_CHECK_TEXT = "LoRaRead link check"


class MeshCoreError(RuntimeError):
    pass


def check(event: Any, what: str) -> Any:
    """A command's reply event -> its payload, or an exception with the radio's reason."""
    from meshcore import EventType

    if event is None or event.type == EventType.ERROR:
        p = getattr(event, "payload", None) or {}
        reason = p.get("code_string") or p.get("reason") or p.get("error_code") or "no answer from the radio"
        raise MeshCoreError(f"{what} failed: {reason}")
    return event.payload


BOOT_WAIT_S = 20     # how long a board that just reset (by our opening its port) gets to answer


async def _quiet_disconnect(mc: Any) -> None:
    try:
        await mc.disconnect()
    except Exception:
        log.debug("disconnect after a failed connect", exc_info=True)


class _Client:
    """The library client, with the close() the shared backend expects."""

    def __init__(self, radio: "MeshCoreRadio", mc: Any) -> None:
        self.radio, self.mc = radio, mc

    def close(self) -> None:
        try:
            self.radio._run(self.mc.disconnect(), timeout=10)
        except Exception:
            log.debug("disconnect failed", exc_info=True)


class MeshCoreRadio(RadioBackend):
    network = "meshcore"
    max_text_bytes = MAX_TEXT
    capabilities = {"traceroute": True, "request_position": False, "contacts": True, "repeaters": True,
                    "rooms": True, "discover": True}
    no_device_message = ("No MeshCore USB device found. Plug in the board "
                         "(flashed with the MeshCore USB companion firmware - see docs/FLASHING.md).")

    def __init__(self, cfg: dict, db: Database, bus: EventBus) -> None:
        super().__init__(cfg, db, bus)
        self.my_key: str | None = None
        self.processor = MeshCoreProcessor(db, bus, lambda: self.my_id, lambda: self.my_key)
        self.info: dict = {}                 # device query reply
        self.channels: list[dict] = []
        self.battery_mv: int | None = None
        self.settings = None                 # set by core (ping_dm_fallback)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending_acks: dict[str, int] = {}     # expected ACK code (hex) -> message row id
        self._probe_ids = itertools.count(random.randint(1, 0x3FFFFFFF))
        self._last_room_login = 0.0
        from .discover import Discovery
        self.discovery = Discovery(self)

    # ---- the library's event loop -------------------------------------------
    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None or self._loop.is_closed():
            loop = asyncio.new_event_loop()
            threading.Thread(target=loop.run_forever, name="meshcore-io", daemon=True).start()
            self._loop = loop
        return self._loop

    def _run(self, coro: Any, timeout: float = 20) -> Any:
        fut = asyncio.run_coroutine_threadsafe(coro, self._ensure_loop())
        try:
            return fut.result(timeout)
        except TimeoutError:
            fut.cancel()
            raise MeshCoreError("the radio did not answer in time")

    def _spawn(self, coro: Any) -> None:
        fut = asyncio.run_coroutine_threadsafe(coro, self._ensure_loop())

        def done(f) -> None:
            if not f.cancelled() and f.exception():
                log.warning("radio task failed: %s", f.exception())

        fut.add_done_callback(done)

    def stop(self) -> None:
        super().stop()
        loop, self._loop = self._loop, None
        if loop is not None:
            loop.call_soon_threadsafe(loop.stop)

    def start(self) -> None:
        super().start()
        self._start_thread(self._sync_loop, "radio-sync")

    # ---- connecting ------------------------------------------------------------
    async def _create_client(self, port: str) -> Any:
        """Open the port once, then keep asking while the board boots.

        Opening the port of a USB-serial ESP32 board (Heltec V3: CP2102) resets it, and it needs a few seconds to boot.
        The library's own create_serial() asks for 2 s, then reopens the port with DTR changed, which resets the board
        again, so it never finishes booting. Here the port stays open and the control lines are left alone."""
        from meshcore import EventType, MeshCore
        from meshcore.serial_cx import SerialConnection

        mc = MeshCore(SerialConnection(port, 115200, cx_dly=0.1))
        await mc.dispatcher.start()
        try:
            if await mc.connection_manager.connect() is None:
                raise MeshCoreError(f"could not open {port}")
            deadline = time.monotonic() + BOOT_WAIT_S
            while time.monotonic() < deadline and not self._stop.is_set():
                res = await mc.commands.send_appstart(timeout=2)
                if res is not None and res.type != EventType.ERROR:
                    return mc
                await asyncio.sleep(0.5)
        except BaseException:
            await _quiet_disconnect(mc)
            raise
        await _quiet_disconnect(mc)
        return None

    def _open(self, port: str) -> None:
        mc = self._run(self._create_client(port), timeout=40)
        if mc is None:
            raise MeshCoreError(f"No answer from a MeshCore companion on {port}. "
                                "Is it flashed with the USB companion firmware?")
        self.iface = _Client(self, mc)

    def _after_connect(self) -> None:
        mc = self.iface.mc
        self.info = check(self._run(mc.commands.send_device_query()), "device query")
        me = dict(mc.self_info or {})
        key = (me.get("public_key") or "").lower()
        if not key:
            raise MeshCoreError("the radio did not report its identity")
        self.my_key, self.my_id = key, node_id_of(key)
        self.connected_at = self.last_rx = time.time()
        self._mark_self()
        lat, lon = me.get("adv_lat"), me.get("adv_lon")
        self.db.upsert_node(self.my_id, pubkey=key, long_name=me.get("name") or None,
                            short_name=(me.get("name") or "")[:16] or None, kind="companion", role="COMPANION",
                            hw_model=self.info.get("model") or None,
                            lat=lat if lat or lon else None, lon=lon if lat or lon else None)
        self._run(self._setup(mc, me), timeout=90)
        self._record_gap()
        log.info("connected to %s on %s as %s (MeshCore %s)", me.get("name"), self.port, self.my_id,
                 self.info.get("ver") or self.info.get("fw ver"))
        self._set_state("connected")

    async def _setup(self, mc: Any, me: dict) -> None:
        from meshcore import EventType

        # the radio's clock stamps what we send; a failure (radio already ahead) is harmless
        await mc.commands.set_time(int(time.time()))
        if not me.get("manual_add_contacts"):
            check(await mc.commands.set_manual_add_contacts(True), "turning on manual contact approval")
            self.db.log_setting("contacts", "manual_add", False, True)

        def on(event_type, handler):
            async def cb(event):
                self.last_rx = time.time()
                try:
                    handler(event.payload)
                except Exception:
                    log.exception("failed to process %s", event_type)

            mc.subscribe(event_type, cb)

        on(EventType.CONTACT_MSG_RECV, self.processor.contact_message)
        on(EventType.CHANNEL_MSG_RECV, self.processor.channel_message)
        on(EventType.NEW_CONTACT, self.processor.new_contact)
        on(EventType.ADVERTISEMENT, self.processor.advertisement)
        on(EventType.RX_LOG_DATA, self.processor.rx_log)
        on(EventType.ACK, self._on_ack)

        async def lost(event):
            if self.iface is not None and self.iface.mc is mc:
                self._lost.set()

        mc.subscribe(EventType.DISCONNECTED, lost)
        await self.refresh_contacts(mc)
        await self.refresh_channels(mc)
        await self.refresh_battery(mc)
        await mc.start_auto_message_fetching()    # also drains what queued on the radio while we were away

    def _alive_check(self) -> bool:
        client = self.iface
        if client is None:
            return False
        try:
            self._run(self.refresh_battery(client.mc), timeout=10)
            return True
        except Exception:
            return False

    async def refresh_battery(self, mc: Any) -> None:
        p = check(await mc.commands.get_bat(), "battery query")
        self.battery_mv = p.get("level") or None
        if self.battery_mv and self.my_id:
            self.db.upsert_node(self.my_id, voltage=round(self.battery_mv / 1000, 2))

    async def refresh_contacts(self, mc: Any) -> int:
        contacts = check(await mc.commands.get_contacts(), "reading contacts")
        present = set()
        for c in contacts.values():
            nid = self.processor.contact(c, "approved")
            if nid:
                present.add(nid)
        for r in self.db.query("SELECT node_id FROM nodes WHERE contact_state='approved'"):
            if r["node_id"] not in present:
                self.db.upsert_node(r["node_id"], contact_state="pending")
        self.bus.publish("nodes_synced", {"count": len(present)})
        return len(present)

    async def refresh_channels(self, mc: Any) -> None:
        from meshcore import EventType

        out = []
        for i in range(int(self.info.get("max_channels") or 8)):
            ev = await mc.commands.get_channel(i)
            if ev.type == EventType.ERROR:
                break
            p = ev.payload
            if p.get("channel_name"):
                out.append({"index": i, "name": p["channel_name"], "secret": bytes(p.get("channel_secret") or b"")})
        self.channels = out

    def _sync_loop(self) -> None:
        interval = float(self.cfg["radio"].get("nodedb_sync_s", 60))
        while not self._stop.wait(interval):
            client = self.iface
            if self.state != "connected" or client is None:
                continue
            try:
                self._run(self.refresh_contacts(client.mc), timeout=60)
                self._run(self.refresh_battery(client.mc), timeout=10)
                if time.time() - self._last_room_login > ROOM_LOGIN_EVERY_S:
                    self.login_rooms()
            except Exception as e:
                log.warning("radio sync failed: %s", e)

    # ---- sending -----------------------------------------------------------------
    def _contact(self, node_id: str) -> dict:
        n = self.db.get_node(node_id) or {}
        if n.get("contact_state") != "approved" or not n.get("contact_json"):
            raise MeshCoreError("not in the radio's contact list - add it on the Nodes tab first")
        return json.loads(n["contact_json"])

    def _transmit(self, iface, msg_id: int, text: str, dest: str, channel: int, reply_to: int | None) -> int | None:
        mc = iface.mc
        if dest == "^all":
            check(self._run(mc.commands.send_chan_msg(channel, text)), "channel message")
            return None
        contact = self._contact(dest)

        async def send() -> int:
            p = check(await mc.commands.send_msg(contact, text), "message")
            code = p["expected_ack"].hex()
            self._pending_acks[code] = msg_id      # registered before the ACK can be processed (same loop)
            asyncio.get_running_loop().call_later(max(10.0, p.get("suggested_timeout", 8000) / 800),
                                                  self._ack_timeout, code)
            return int.from_bytes(p["expected_ack"], "little")

        return self._run(send())

    def _on_ack(self, payload: dict) -> None:
        msg_id = self._pending_acks.pop(payload.get("code") or "", None)
        if msg_id:
            self.db.update_message(msg_id, status="acked")
            self.bus.publish("message_status", {"id": msg_id, "status": "acked"})

    def _ack_timeout(self, code: str) -> None:
        msg_id = self._pending_acks.pop(code, None)
        if msg_id:
            self.db.update_message(msg_id, status="failed:no ACK")
            self.bus.publish("message_status", {"id": msg_id, "status": "failed"})

    def request_position(self, dest: str):
        raise MeshCoreError("MeshCore has no position request; positions arrive with adverts and telemetry")

    # ---- contacts (the user approves each one) -------------------------------------
    def add_contact(self, mc: Any, node_id: str) -> None:
        n = self.db.get_node(node_id) or {}
        if not n.get("contact_json"):
            raise MeshCoreError("No advert with this node's details has been heard yet. Wait for it to advertise.")
        check(self._run(mc.commands.add_contact(json.loads(n["contact_json"]))), "adding the contact "
              "(is the radio's contact list full?)")
        self.db.upsert_node(node_id, contact_state="approved")

    def remove_contact(self, mc: Any, node_id: str) -> None:
        check(self._run(mc.commands.remove_contact(self._contact(node_id)["public_key"])), "removing the contact")
        self.db.upsert_node(node_id, contact_state="pending")

    # ---- repeaters and room servers -------------------------------------------------
    async def _login(self, mc: Any, node_id: str) -> bool:
        password = self.db.get_secret(node_id)
        if password is None:
            return False
        return await mc.commands.send_login_sync(self._contact(node_id), password, min_timeout=10) is not None

    def login_rooms(self) -> None:
        """Log in to every room server with a saved password, so it sends us its posts."""
        client = self.iface
        if client is None:
            return
        self._last_room_login = time.time()
        rooms = [r["node_id"] for r in self.db.query("SELECT node_id FROM nodes WHERE kind='room' "
                                                     "AND contact_state='approved'")
                 if r["node_id"] in self.db.secret_nodes()]

        async def go() -> None:
            for node_id in rooms:
                ok = await self._login(client.mc, node_id)
                log.info("room %s: login %s", self.db.node_name(node_id), "ok" if ok else "got no answer")

        if rooms:
            self._spawn(go())

    # ---- link checks ------------------------------------------------------------------
    def probe_kind_for(self, node: dict, wanted: str) -> str | None:
        """Only repeaters and rooms answer a path trace; chat nodes are always pinged. None: don't check it."""
        if node.get("contact_state") == "pending":
            return None          # not a contact, so no request can be sent: that says nothing about its signal
        if (node.get("kind") or "companion") not in ("repeater", "room"):
            return "ping"
        if wanted == "auto":
            return "ping" if node.get("hops_away") == 0 else "traceroute"
        return wanted

    def start_probe(self, iface, kind: str, dest: str, info: dict, tester) -> int:
        probe_id = next(self._probe_ids)
        tester.mark_sent(info, probe_id)
        self._spawn(self._probe(iface.mc, kind, dest, probe_id, info, tester))
        return probe_id

    async def _probe(self, mc: Any, kind: str, dest: str, probe_id: int, info: dict, tester) -> None:
        try:
            contact = self._contact(dest)
            node = self.db.get_node(dest) or {}
            if kind == "traceroute":
                await self._trace(mc, dest, node, contact, probe_id, info, tester)
            elif node.get("kind") in ("repeater", "room"):
                await self._ping_server(mc, dest, contact, info, tester)
            else:
                await self._ping_chat(mc, dest, node, contact, info, tester)
        except Exception as e:
            tester.finish(info, status="failed:send", error=str(e))

    def _heard_since(self, t: float) -> dict:
        """SNR/RSSI of a packet heard directly (0 hops) since t: the answer we were waiting for."""
        d = self.processor.last_direct
        return {"snr": d[1], "rssi": d[2]} if d and d[0] >= t else {}

    async def _ping_server(self, mc: Any, dest: str, contact: dict, info: dict, tester) -> None:
        started = time.time()
        logged_in = await self._login(mc, dest)
        status = await mc.commands.req_status_sync(contact, min_timeout=10)
        if not status:
            hint = "" if logged_in else " (no password saved, or login got no answer)"
            tester.finish(info, status="timeout", error="no answer" + hint)
            return
        heard = self._heard_since(started)
        hops = max(0, int(contact.get("out_path_len") or 0))
        self.processor.repeater_status(dest, status)
        tester.finish(info, status="ok", hops=hops, **heard)
        neighbours = await mc.commands.fetch_all_neighbours(contact, pubkey_prefix_length=6, min_timeout=10)
        if neighbours:
            self.processor.neighbours(dest, neighbours.get("neighbours"))

    async def _ping_chat(self, mc: Any, dest: str, node: dict, contact: dict, info: dict, tester) -> None:
        """Silent methods first: telemetry (the node may refuse), then path discovery. Optionally a visible DM."""
        from meshcore import EventType

        started = time.time()
        lpp = await mc.commands.req_telemetry_sync(contact, min_timeout=10)
        if lpp is not None:
            self.processor.telemetry(dest, lpp)
            self.db.upsert_node(dest, last_seen=time.time())
            tester.finish(info, status="ok", hops=node.get("hops_away"), **self._heard_since(started))
            return
        found = await mc.commands.send_path_discovery_sync(contact, min_timeout=10)
        if found is not None and dest.startswith((found.payload.get("pubkey_pre") or "?").lower()):
            hops = found.payload.get("out_path_len")
            self.db.upsert_node(dest, last_seen=time.time(), hops_away=hops)
            tester.finish(info, status="ok", hops=hops, **self._heard_since(started))
            return
        if node.get("is_mine") and self.settings is not None and self.settings.get("ping_dm_fallback"):
            p = check(await mc.commands.send_msg(contact, DM_CHECK_TEXT), "test message")
            row = dict(packet_id=None, rx_time=time.time(), direction="out", from_id=self.my_id, to_id=dest,
                       channel=0, is_dm=1, text=DM_CHECK_TEXT, status="sent", source="probe")
            row["id"] = self.db.insert_message(**row)
            self.bus.publish("message", row)
            ack = await mc.wait_for_event(EventType.ACK, {"code": p["expected_ack"].hex()},
                                          max(15.0, p.get("suggested_timeout", 8000) / 800))
            status = "acked" if ack else "failed:no ACK"
            self.db.update_message(row["id"], status=status)
            self.bus.publish("message_status", {"id": row["id"], "status": status})
            if ack:
                self.db.upsert_node(dest, last_seen=time.time())
                tester.finish(info, status="ok", hops=node.get("hops_away"), **self._heard_since(started))
                return
        tester.finish(info, status="timeout", error="no answer to telemetry or path discovery "
                                                    "(the node may not permit them)")

    async def _trace(self, mc: Any, dest: str, node: dict, contact: dict, probe_id: int, info: dict, tester) -> None:
        from meshcore import EventType

        if node.get("kind") not in ("repeater", "room"):
            tester.finish(info, status="failed:unsupported", error="only repeaters and rooms answer a path trace")
            return
        out_len = contact.get("out_path_len", -1)
        out_path = contact.get("out_path") or ""
        size = int(contact.get("out_path_hash_mode") or 0) + 1
        if out_len is None or out_len < 0:      # no known route yet: discover one
            found = await mc.commands.send_path_discovery_sync(contact, min_timeout=10)
            if found is None:
                tester.finish(info, status="timeout", error="no route found")
                return
            out_len = found.payload.get("out_path_len", 0)
            out_path = found.payload.get("out_path") or ""
            size = int(found.payload.get("out_path_hash_len") or 1)
        width = 1 if size == 1 else 2           # a trace can carry 1- or 2-byte hashes here
        hops = [out_path[i:i + 2 * width] for i in range(0, out_len * 2 * size, 2 * size)]
        target = contact["public_key"][:2 * width]
        tag = random.randint(1, 0x7FFFFFFF)
        path = ",".join([*hops, target, *reversed(hops)])
        sent = check(await mc.commands.send_trace(tag=tag, path=path), "path trace")
        ev = await mc.wait_for_event(EventType.TRACE_DATA, {"tag": tag},
                                     max(15.0, sent.get("suggested_timeout", 8000) / 800))
        if ev is None:
            tester.finish(info, status="timeout", error="the trace did not come back")
            return
        snrs = [p.get("snr") for p in ev.payload.get("path") or []]
        self.db.upsert_node(dest, last_seen=time.time(), hops_away=len(hops))
        self.processor.trace(probe_id, dest, hops, snrs)

    # ---- status ------------------------------------------------------------------------
    def _device_status(self, iface) -> dict:
        me = iface.mc.self_info or {}
        used = self.db.one("SELECT COUNT(*) n FROM nodes WHERE contact_state='approved'")["n"]
        sf = me.get("radio_sf")
        return {
            "long_name": me.get("name"), "short_name": (me.get("name") or "")[:16] or None,
            "hw_model": self.info.get("model"), "firmware": self.info.get("ver") or self.info.get("fw ver"),
            "region": f"{me.get('radio_freq'):g} MHz" if me.get("radio_freq") else None,
            "modem_preset": f"SF{sf}" if sf else None, "role": "Companion", "needs_setup": False,
            "radio": {"freq": me.get("radio_freq"), "bw": me.get("radio_bw"), "sf": sf, "cr": me.get("radio_cr"),
                      "tx_power": me.get("tx_power"), "max_tx_power": me.get("max_tx_power")},
            "contacts": {"used": used, "max": self.info.get("max_contacts")},
            "battery_mv": self.battery_mv,
        }
