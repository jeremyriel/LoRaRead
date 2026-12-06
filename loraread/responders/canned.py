"""Canned 'message received' replies."""
from __future__ import annotations

import random
from typing import Callable

from .base import ReplyContext

DEFAULT_PHRASES: list[str] = [
    "Message received!",
    "Got it, thanks!",
    "Copy that.",
    "Roger, message received.",
    "Received loud and clear.",
    "Your message made it through the mesh!",
    "Ack - message received.",
    "Thanks, I got your message.",
    "10-4, message received.",
    "Received! Thanks for reaching out.",
    "Message logged and received.",
    "Copy, your signal reached me.",
    "Got your message over LoRa!",
    "Affirmative, message received.",
    "Received 5 by 5.",
    "Message in hand, thanks!",
    "Heard you! Message received.",
    "Your packet arrived safely.",
    "Received - thanks for the ping.",
    "Message received, have a good one!",
]


class CannedResponder:
    name = "auto"

    def __init__(self, phrases: Callable[[], list[str] | None] | list[str] | None = None,
                 rng: random.Random | None = None) -> None:
        self._phrases = phrases
        self._rng = rng or random.Random()
        self._last: dict[str, str] = {}

    def phrases(self) -> list[str]:
        p = self._phrases() if callable(self._phrases) else self._phrases
        p = [s.strip() for s in (p or []) if s and s.strip()]
        return p or DEFAULT_PHRASES

    def reply(self, ctx: ReplyContext) -> str | None:
        pool = self.phrases()
        last = self._last.get(ctx.peer_id)
        choices = [p for p in pool if p != last] or pool  # avoid repeating to the same peer twice in a row
        choice = self._rng.choice(choices)
        self._last[ctx.peer_id] = choice
        return choice
