"""Administer a MeshCore repeater that is already up (the attic one), over the air.

The companion logs in to the repeater with its admin password (saved per node, `db.get_secret`), then sends console
commands as CLI messages (`send_cmd`). The repeater answers each one with a CLI message (txt_type 1), which the
processor leaves out of the conversation history. `RemoteConsole` has the same `command()` / `get()` / `reboot()`
as the USB `repeater.Console`, so `repeater.read()`, `validate()` and `apply()` behave the same either way.

Replies can contain a password (the reply to `password ...` echoes it), so nothing sent or received is logged, and
errors name only the command word.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from .repeater import RepeaterError

log = logging.getLogger(__name__)

TXT_CLI = 1
REPLY_TIMEOUT_S = 25      # a few hops of LongFast-like airtime each way, plus the repeater's own delay
LOGIN_EVERY_S = 240       # logins time out on the repeater; log in again before a command after this long


def _payload(event: Any) -> dict | None:
    if event is None:
        return None
    return getattr(event, "payload", event) if not isinstance(event, dict) else event


class RemoteConsole:
    def __init__(self, radio: Any, node_id: str, timeout: float = REPLY_TIMEOUT_S) -> None:
        self.radio, self.node_id, self.timeout = radio, node_id, timeout
        self._logged_in_at = 0.0

    # ---- what repeater.read()/apply() use -------------------------------------
    def command(self, text: str, timeout: float | None = None) -> str:
        if "\r" in text or "\n" in text:
            raise ValueError("line breaks are not allowed")
        what = " ".join(text.split()[:2]) if text.startswith(("get ", "set ")) else text.split()[0]
        wait = max(timeout or 0, self.timeout)
        reply = self.radio._run(self._ask(text, wait, what), timeout=wait * 2 + 15)
        if reply.startswith(("Error", "ERR", "(ERR", "Unknown")):
            raise RepeaterError(f"'{what}' was refused: {reply}")
        return reply

    def wake(self) -> str:
        return self.command("ver")

    def get(self, key: str) -> str:
        return self.command(f"get {key}").removeprefix(">").strip()

    def reboot(self) -> None:
        """No reply comes: the repeater restarts."""
        self.radio._run(self._send_only("reboot"), timeout=self.timeout)

    # ---- over the air -----------------------------------------------------------
    def _mc(self) -> Any:
        client = self.radio.iface
        if client is None:
            raise RepeaterError("the MeshCore radio is not connected")
        return client.mc

    async def login(self) -> None:
        mc = self._mc()
        password = self.radio.db.get_secret(self.node_id)
        if password is None:
            raise RepeaterError("save this repeater's admin password first")
        contact = self.radio._contact(self.node_id)
        reply = _payload(await mc.commands.send_login_sync(contact, password, min_timeout=10))
        if reply is None:
            raise RepeaterError("login got no answer (wrong password, or the repeater is out of reach)")
        if reply.get("is_admin") is False:
            raise RepeaterError("logged in as a guest, not admin: the saved password is the guest password")
        self._logged_in_at = time.monotonic()

    async def _ensure_login(self) -> None:
        if time.monotonic() - self._logged_in_at > LOGIN_EVERY_S:
            await self.login()

    async def _send_only(self, text: str) -> None:
        from .radio import check

        await self._ensure_login()
        check(await self._mc().commands.send_cmd(self.radio._contact(self.node_id), text), "sending the command")

    async def _ask(self, text: str, wait: float, what: str) -> str:
        from meshcore import EventType

        from .radio import check

        await self._ensure_login()
        mc = self._mc()
        contact = self.radio._contact(self.node_id)
        prefix = contact["public_key"][:12]
        reply = asyncio.ensure_future(mc.wait_for_event(
            EventType.CONTACT_MSG_RECV, {"pubkey_prefix": prefix, "txt_type": TXT_CLI}, timeout=wait))
        await asyncio.sleep(0)                  # the waiter is registered before the answer can arrive
        try:
            check(await mc.commands.send_cmd(contact, text), "sending the command")
        except BaseException:
            reply.cancel()
            raise
        event = await reply
        p = _payload(event)
        if p is None:
            raise RepeaterError(f"no answer to '{what}' over the air. The repeater may be out of reach; try again.")
        return str(p.get("text") or "").rstrip("\x00").strip()


def is_admin_target(node: dict) -> bool:
    return node.get("kind") == "repeater"
