"""Responder interface. A responder turns an incoming DM (plus history) into reply text.

To add a new brain (e.g. a different LLM), implement `reply(ctx) -> str | None` and register it
in dispatcher.ReplyDispatcher. Returning None means "no reply" (the dispatcher may fall back to canned).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

MAX_TEXT_BYTES = 200  # Meshtastic text payload limit is ~228 bytes; stay safely below.


@dataclass
class ReplyContext:
    peer_id: str
    peer_name: str
    text: str
    channel: int = 0
    my_id: str | None = None
    my_name: str | None = None
    # oldest -> newest; each {"direction": "in"|"out", "text": str, "rx_time": float}
    history: list[dict] = field(default_factory=list)
    # appended to the system prompt (e.g. live network status for DMs from my own nodes)
    system_extra: str = ""
    max_bytes: int = MAX_TEXT_BYTES   # the connected radio's text limit


class Responder(Protocol):
    name: str

    def reply(self, ctx: ReplyContext) -> str | None: ...


def truncate_bytes(text: str, max_bytes: int = MAX_TEXT_BYTES) -> str:
    """Trim text so its UTF-8 encoding fits in max_bytes, without splitting a character."""
    text = " ".join(text.split())
    b = text.encode("utf-8")
    if len(b) <= max_bytes:
        return text
    cut = b[: max_bytes - 3].decode("utf-8", errors="ignore").rstrip()
    return cut + "..."
