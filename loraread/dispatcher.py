"""Decides whether/how to answer an incoming DM and hands the reply to the radio send queue.

Every incoming DM gets a `reply_status` so the UI shows what happened to it:
  queued -> replied            normal auto/LLM reply
  deferred -> replied          arrived inside the per-sender cooldown; one reply is sent when the cooldown ends
  batched                      a later DM from the same sender superseded this deferred one (covered by that reply)
  skipped:manual / skipped:off / skipped:mqtt   no automatic reply by design
  skipped:filter               the sender isn't allowed by the "Reply to" setting (★ only / ★ + ◆)
  failed                       responder or radio error
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any, Callable, Protocol

from .db import Database, Settings
from .modes import ModeManager
from .responders.base import MAX_TEXT_BYTES, ReplyContext, truncate_bytes
from .responders.canned import CannedResponder
from .responders.ollama import OllamaResponder

log = logging.getLogger(__name__)


class Sender(Protocol):
    def send_text(self, text: str, dest: str, channel: int = 0, source: str = "manual",
                  reply_to: int | None = None) -> int: ...


class ReplyDispatcher:
    def __init__(self, db: Database, settings: Settings, modes: ModeManager, sender: Sender,
                 clock: Callable[[], float] = time.monotonic, threaded: bool = True, bus: Any = None) -> None:
        self.db = db
        self.settings = settings
        self.modes = modes
        self.sender = sender
        self.clock = clock
        self.bus = bus
        self.canned = CannedResponder(lambda: settings.get("canned_phrases"))
        from .llmlog import LlmLog
        self.llm_log = LlmLog(db, bus)
        self.llm = OllamaResponder(settings.get, call_log=self.llm_log)
        self.netstatus = None  # netstatus.NetworkStatus, set by core: status commands + LLM status context
        self._last_reply: dict[str, float] = {}
        self._pending: dict[str, tuple[float, dict, str | None]] = {}  # peer -> (due, msg, my_id)
        self._lock = threading.Lock()
        self._threaded = threaded
        self._q: queue.Queue = queue.Queue()
        if threaded:
            threading.Thread(target=self._worker, name="reply-worker", daemon=True).start()
            threading.Thread(target=self._deferred_loop, name="reply-deferred", daemon=True).start()

    def _limit(self) -> int:
        return getattr(self.sender, "max_text_bytes", MAX_TEXT_BYTES)

    # ------------------------------------------------------------------
    def _status(self, msg: dict, status: str) -> None:
        if msg.get("id"):
            self.db.update_message(msg["id"], reply_status=status)
            if self.bus:
                self.bus.publish("reply_status", {"id": msg["id"], "reply_status": status})

    REPLY_FILTERS = ("all", "mine_friends", "mine")

    def allowed(self, peer: str) -> bool:
        """The "Reply to" setting: everyone, my nodes (★) and friends (◆), or only my nodes."""
        flt = self.settings.get("reply_filter") or "all"
        if flt == "all":
            return True
        node = self.db.get_node(peer) or {}
        if node.get("is_mine"):
            return True
        return flt == "mine_friends" and bool(node.get("is_friend"))

    # called from the packet processor for every incoming DM row
    def on_dm(self, msg: dict, my_id: str | None) -> str:
        """Returns a short reason string (useful for logs/tests)."""
        peer = msg.get("from_id")
        if not peer or peer == my_id:
            return "skip:self"
        mode = self.modes.effective
        if mode in ("manual", "off"):
            self._status(msg, f"skipped:{mode}")
            return f"skip:{mode}"
        if msg.get("via_mqtt") and not self.settings.get("reply_to_mqtt"):
            self._status(msg, "skipped:mqtt")
            return "skip:mqtt"
        if not self.allowed(peer):
            self._status(msg, "skipped:filter")
            return "skip:filter"
        cooldown = float(self.settings.get("reply_cooldown_s") or 0)
        now = self.clock()
        prev = None
        with self._lock:
            last = self._last_reply.get(peer)
            deferred = last is not None and now - last < cooldown
            if deferred:
                prev = self._pending.get(peer)
                self._pending[peer] = (last + cooldown, msg, my_id)
            else:
                self._last_reply[peer] = now
        if not deferred:
            self._status(msg, "queued")      # set BEFORE sending so it can't overwrite "replied"
            self._enqueue(msg, my_id, mode)
            return f"reply:{mode}"
        if prev:
            self._status(prev[1], "batched")
        self._status(msg, "deferred")
        return "defer:cooldown"

    def _enqueue(self, msg: dict, my_id: str | None, mode: str) -> None:
        job = (msg, my_id, mode)
        if self._threaded:
            self._q.put(job)
        else:
            self._handle(*job)

    def flush_due(self) -> int:
        """Send replies whose cooldown has expired. Returns how many were released."""
        now = self.clock()
        due = []
        with self._lock:
            for peer, (t, msg, my_id) in list(self._pending.items()):
                if now >= t:
                    due.append((peer, msg, my_id))
                    del self._pending[peer]
                    self._last_reply[peer] = now
        for peer, msg, my_id in due:
            mode = self.modes.effective
            if mode in ("manual", "off"):
                self._status(msg, f"skipped:{mode}")
                continue
            self._status(msg, "queued")
            self._enqueue(msg, my_id, mode)
        return len(due)

    def _deferred_loop(self) -> None:
        while True:
            time.sleep(1)
            try:
                self.flush_due()
            except Exception:
                log.exception("deferred reply flush failed")

    def _worker(self) -> None:
        while True:
            job = self._q.get()
            try:
                self._handle(*job)
            except Exception:
                log.exception("reply failed")
                self._status(job[0], "failed")

    def _context(self, msg: dict, my_id: str | None) -> ReplyContext:
        peer = msg["from_id"]
        n = int(self.settings.get("ollama_history") or 0)
        hist = self.db.conversation_messages(f"dm:{peer}", my_id, limit=n) if n > 0 else []
        # drop stale turns: a new chat after "bye" shouldn't start with the old conversation's (often terse) replies,
        # which a small model copies. The DM being answered is always kept.
        max_age = float(self.settings.get("ollama_history_max_age_min") or 0)
        if max_age > 0:
            cutoff = time.time() - max_age * 60
            hist = [h for h in hist if (h.get("rx_time") or 0) >= cutoff or h.get("id") == msg.get("id")]
        return ReplyContext(
            peer_id=peer,
            peer_name=self.db.node_name(peer),
            text=msg.get("text") or "",
            channel=msg.get("channel") or 0,
            my_id=my_id,
            my_name=self.db.node_name(my_id) if my_id else None,
            history=[{"direction": h["direction"], "text": h["text"], "rx_time": h["rx_time"]} for h in hist],
            max_bytes=self._limit(),
        )

    def _send_command_reply(self, msg: dict, ctx: ReplyContext, answer: str) -> None:
        """Exact app-generated answer to a status command (no LLM). Shown in the LLM console as a command."""
        cid = self.llm_log.start(kind="command", peer_id=ctx.peer_id, msg_id=msg.get("id"), prompt=ctx.text,
                                 host="", model="", request={})
        answer = truncate_bytes(answer, self._limit())
        self.llm_log.update(cid, status="ok", latency_s=0, done_time=time.time(), response=answer, reply=answer)
        if self.modes.effective in ("manual", "off"):
            self._status(msg, f"skipped:{self.modes.effective}")
            self.llm_log.update(cid, outcome=f"skipped:{self.modes.effective}")
            return
        sent_id = self.sender.send_text(answer, dest=ctx.peer_id, channel=ctx.channel, source="cmd",
                                        reply_to=msg.get("packet_id"))
        self._status(msg, "replied")
        self.llm_log.update(cid, outcome="sent", sent_text=answer, sent_msg_id=sent_id if isinstance(sent_id, int) else None)

    def _handle(self, msg: dict, my_id: str | None, mode: str) -> None:
        # Re-check: the user may have grabbed manual control while an LLM call was pending.
        if self.modes.effective in ("manual", "off"):
            self._status(msg, f"skipped:{self.modes.effective}")
            return
        ctx = self._context(msg, my_id)
        text, source, fallback = None, mode, False
        meta: dict = {"kind": "dm", "msg_id": msg.get("id")}
        # Network health is only ever given to my own ★ nodes - anyone else on the mesh gets normal replies.
        mine = bool(self.netstatus) and self.netstatus.is_mine(ctx.peer_id)
        if mine and self.settings.get("status_commands"):
            try:
                answer = self.netstatus.command_reply(ctx.text)
            except Exception:
                log.exception("status command failed")
                answer = None
            if answer:
                self._send_command_reply(msg, ctx, answer)
                return
        if mode == "llm" and mine and self.settings.get("llm_status_context") and self.netstatus.is_network_question(ctx.text):
            try:
                ctx.system_extra = self.netstatus.llm_block(ctx.text)
            except Exception:
                log.exception("network status for LLM failed")
        if mode == "llm":
            text = self.llm.reply(ctx, meta)
            if not text:
                source, fallback = "auto", True
                if self.bus:
                    self.bus.publish("llm_error", {"error": self.llm.last_error, "peer": ctx.peer_id})
        if not text:
            text = self.canned.reply(ctx)
        if not text or self.modes.effective in ("manual", "off"):
            self._status(msg, f"skipped:{self.modes.effective}")
            self.llm_log.update(meta.get("call_id"), outcome=f"skipped:{self.modes.effective}")
            return
        text = truncate_bytes(text, self._limit())
        sent_id = self.sender.send_text(text, dest=ctx.peer_id, channel=ctx.channel,
                                        source=source, reply_to=msg.get("packet_id"))
        self._status(msg, "replied:llm_failed" if fallback else "replied")
        self.llm_log.update(meta.get("call_id"), outcome="canned_fallback" if fallback else "sent",
                            sent_text=text, sent_msg_id=sent_id if isinstance(sent_id, int) else None)
