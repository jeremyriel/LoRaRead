"""Topics the LLM must never talk about, enforced in code (a 1B model doesn't reliably follow prompt rules alone).

Romance in any form: dating, crushes, flirting, kissing, love lives, boyfriends/girlfriends, marriage, plus sexual
content - also as a joke or about animals ("doggy date", "romantic streak").

Used by OllamaResponder:
  * an incoming DM on a blocked topic is answered with a fixed redirect - the LLM is not asked;
  * an LLM reply on a blocked topic is retried once without history, then replaced by the redirect;
  * history messages on a blocked topic are left out so they can't steer later replies.
Plain "love" ("I love cows", "animal lovers"), calendar dates ("what's the date"), "lovebirds" and
"naked mole rat" are deliberately NOT matched.
"""
from __future__ import annotations

import itertools
import re

ROMANCE = re.compile(
    r"\b("
    r"romance|romantic\w*|romeo|"
    r"dating|(?:a|on|first|second|next|doggy|dinner|movie|blind|hot|play|cute|double|lunch|coffee)\s+dates?|"
    r"date\s+(?:me|you|him|her|them|someone|anyone|night)|"
    r"kiss\w*|smooch\w*|make\s*out|making\s+out|french\s+kiss\w*|"
    r"crush(?:es|ing)?\s+on|(?:a|my|your|his|her|big)\s+crush|"
    r"flirt\w*|boyfriends?|girlfriends?|"
    r"love\s+(?:life|lives|interests?|letters?|notes?|story|stories)|in\s+love|fall(?:ing|en)?\s+in\s+love|"
    r"sweethearts?|valentines?|soul\s*mates?|"
    r"marry\w*|marriage|weddings?|honeymoon\w*|engaged\s+to|"
    r"sex|sexy|sexual\w*|nudes?|nudity"
    r")\b", re.I)

TOPIC_RULE = ("Never talk about romance, dating, crushes, flirting, kissing, love lives or anything like that - "
              "not even as a joke or about animals or pets. If asked, say that's not something you chat about and "
              "suggest another topic.")

REDIRECTS = [
    "That's not something I chat about. Let's talk about something else - what's been fun for you lately?",
    "I keep my chats to other topics. Tell me about something fun you did today!",
    "Let's switch topics! What's your favorite animal fact?",
]
_cycle = itertools.cycle(REDIRECTS)


def blocked_topic(text: str | None) -> str | None:
    """The blocked phrase found in text (e.g. 'doggy date'), or None."""
    m = ROMANCE.search(text or "")
    return m.group(0) if m else None


def redirect() -> str:
    return next(_cycle)
