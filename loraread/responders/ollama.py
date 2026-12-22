"""Ollama LLM responder. Uses only the stdlib HTTP client.

Enable it in the web UI: top bar -> LLM. If Ollama is unreachable or errors, the dispatcher falls back to the
canned responder and the failure is reported in the UI (last_error / 'llm_error' event).
"""
from __future__ import annotations

import difflib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Callable

from .base import ReplyContext, truncate_bytes
from .topics import TOPIC_RULE, blocked_topic, redirect

log = logging.getLogger(__name__)

# Both networks share one Ollama on a CPU-only machine: two requests at once would each run at half speed, so they
# take turns.
CHAT_LOCK = threading.Lock()

# "I'm a bot" style non-answers. A 1B model copies these from its history, so they are left out of the history and
# a reply that is only this is asked again.
DEFLECT = re.compile(r"\b(i(\s*a|['’])?m\s+(just\s+)?(a\s+|an\s+)?(bot|ai|robot|language model)\b|as an ai\b|"
                     r"no (personal )?(preferences|opinions)\b|don'?t have (personal )?(preferences|opinions|feelings)\b)",
                     re.I)
# said right before the new DM: small models weigh the last thing they read most
REMINDER = ("Reminder: follow the instructions above and reply to what the person just said, in one or two "
            "complete, friendly sentences with a bit of personality.")
MIN_HISTORY_REPLY_WORDS = 4


def resolve_model(wanted: str, installed: list[str]) -> str | None:
    """Map a configured name to an installed model.

    Ollama treats 'llama3.2' as 'llama3.2:latest'. If that exact tag isn't installed but exactly one
    'llama3.2:<tag>' is (e.g. llama3.2:1b), use it instead of failing with 404."""
    wanted = (wanted or "").strip()
    if not wanted:
        return installed[0] if len(installed) == 1 else None
    if wanted in installed:
        return wanted
    if ":" not in wanted:
        if f"{wanted}:latest" in installed:
            return f"{wanted}:latest"
        same_family = [m for m in installed if m.split(":")[0] == wanted]
        if len(same_family) == 1:
            return same_family[0]
    return None


class OllamaResponder:
    name = "llm"

    def __init__(self, settings: Callable[[str], object], call_log=None) -> None:
        self._get = settings  # settings.get
        self.call_log = call_log  # llmlog.LlmLog: every call is shown in the UI's LLM console
        self.last_error: str | None = None
        self.last_ok: float | None = None
        self.last_latency_s: float | None = None
        self.last_model: str | None = None
        self._resolved: tuple[str, str, str] | None = None  # (host, wanted, resolved)

    def _host(self) -> str:
        return str(self._get("ollama_host")).rstrip("/")

    def model(self) -> str:
        host, wanted = self._host(), str(self._get("ollama_model") or "")
        if self._resolved and self._resolved[:2] == (host, wanted):
            return self._resolved[2]
        try:
            installed = self.list_models(host)
        except Exception:
            return wanted  # let the chat call report the connection error
        resolved = resolve_model(wanted, installed)
        if resolved is None:
            raise LookupError(f"model '{wanted}' is not installed in Ollama "
                              f"(installed: {', '.join(installed) or 'none'}). Run: ollama pull {wanted}")
        if resolved != wanted:
            log.info("Ollama model '%s' not installed as-is; using '%s'", wanted, resolved)
        self._resolved = (host, wanted, resolved)
        return resolved

    def _messages(self, ctx: ReplyContext) -> list[dict]:
        system = str(self._get("ollama_system_prompt"))
        if ctx.system_extra:
            system += "\n\n" + ctx.system_extra
        msgs = [{"role": "system", "content": system}]
        hist = list(ctx.history)
        if hist and hist[-1].get("direction") == "in" and hist[-1].get("text") == ctx.text:
            hist = hist[:-1]  # the DM being answered goes last, after the reminder
        for h in hist:
            text = h.get("text") or ""
            if h["direction"] != "in" and not self.good_history_reply(text):
                continue  # drop the model's own terse / "I'm a bot" replies so it doesn't copy them
            if blocked_topic(text):
                continue  # romance etc. never goes back to the model
            msgs.append({"role": "user" if h["direction"] == "in" else "assistant", "content": text})
        if len(msgs) > 1:
            msgs.append({"role": "system", "content": REMINDER})
        msgs.append({"role": "user", "content": ctx.text})
        return msgs

    @staticmethod
    def good_history_reply(text: str) -> bool:
        words = len((text or "").split())
        # a long, playful answer that happens to mention being a robot is fine; short deflections are not
        return words >= MIN_HISTORY_REPLY_WORDS and not (DEFLECT.search(text or "") and words <= 8)

    @staticmethod
    def is_deflection(text: str) -> bool:
        """A reply that is only "I'm a bot / no preferences" (short and deflecting), not a real answer."""
        return bool(DEFLECT.search(text or "")) and len((text or "").split()) <= 8

    @staticmethod
    def _norm(text: str) -> str:
        t = re.sub(r"\bi['’]?m\b", "i am", (text or "").lower())   # "I'm" / "im" -> "i am"
        t = re.sub(r"[^a-z0-9 ]+", "", t)
        return " ".join(t.split())

    def repeats_recent(self, text: str, history: list[dict], last_n: int = 6) -> str | None:
        """The earlier reply that `text` repeats (same or nearly the same words), or None.
        Small models copy their own recent replies from the history; this catches that loop."""
        new = self._norm(text)
        if not new:
            return None
        recent = [h for h in history if h.get("direction") == "out" and h.get("text")][-last_n:]
        for h in reversed(recent):
            old = self._norm(h["text"])
            if old and (old == new or difflib.SequenceMatcher(None, old, new).ratio() >= 0.85):
                return h["text"]
        return None

    def _chat(self, model: str, messages: list[dict], options: dict) -> tuple[int, dict]:
        body = json.dumps({
            "model": model,
            "messages": messages,
            "stream": False,
            "keep_alive": "30m",            # keep the model loaded so replies stay fast
            "options": options,
        }).encode()
        req = urllib.request.Request(f"{self._host()}/api/chat", data=body, headers={"Content-Type": "application/json"})
        with CHAT_LOCK, urllib.request.urlopen(req, timeout=float(self._get("ollama_timeout_s") or 45)) as r:
            return r.status, json.loads(r.read())

    def reply(self, ctx: ReplyContext, meta: dict | None = None) -> str | None:
        """meta (optional, in/out): {"kind": "dm"|"test", "msg_id": int} -> also gets "call_id" (LLM console row)."""
        meta = meta if meta is not None else {}
        t0 = time.monotonic()
        messages = self._messages(ctx)
        options = {"num_predict": 120}
        cid = None
        if self.call_log:
            try:
                cid = meta["call_id"] = self.call_log.start(
                    kind=meta.get("kind", "dm"), peer_id=None if ctx.peer_id == "!test" else ctx.peer_id,
                    msg_id=meta.get("msg_id"), prompt=ctx.text, host=self._host(),
                    model=str(self._get("ollama_model") or ""), request={"messages": messages, "options": options})
            except Exception:
                log.exception("LLM console log failed")
        http_status = None
        hit = blocked_topic(ctx.text)
        if hit:
            out = redirect()
            self.last_error, self.last_latency_s = None, round(time.monotonic() - t0, 2)
            if cid:
                self.call_log.update(cid, status="ok", latency_s=self.last_latency_s, done_time=time.time(),
                                     response=out, reply=out, stats={"blocked": {"where": "dm", "matched": hit}})
            log.info("DM on a blocked topic (%r) - sent a fixed redirect, LLM not asked", hit)
            return out
        try:
            model = self.model()
            if cid:
                self.call_log.update(cid, model=model)
            http_status, data = self._chat(model, messages, options)
            text = (data.get("message") or {}).get("content", "").strip()
            if not text:
                raise ValueError("Ollama returned an empty reply")
            # repeat check: if it parroted one of its recent replies, ask once more WITHOUT the history
            retry = None
            repeated = self.repeats_recent(text, ctx.history) or ("(only said it's a bot)" if self.is_deflection(text) else None)
            if repeated:
                fresh = [messages[0], {"role": "user", "content": ctx.text}]
                http_status, data2 = self._chat(model, fresh, options)
                text2 = (data2.get("message") or {}).get("content", "").strip()
                retry = {"first_reply": text, "repeated": repeated, "used_second": bool(text2),
                         "messages": len(fresh)}
                if text2:
                    text, data = text2, data2
                log.info("LLM repeated an earlier reply (%r) - asked again without history", repeated)
            blocked = None
            hit = blocked_topic(text)
            if hit:
                fresh = [{"role": "system", "content": messages[0]["content"] + "\n\n" + TOPIC_RULE},
                         {"role": "user", "content": ctx.text}]
                http_status, data2 = self._chat(model, fresh, options)
                text2 = (data2.get("message") or {}).get("content", "").strip()
                blocked = {"where": "reply", "matched": hit, "first_reply": text}
                if text2 and not blocked_topic(text2):
                    text, data, blocked["fixed_by"] = text2, data2, "retry"
                else:
                    text, blocked["fixed_by"] = redirect(), "redirect"
                log.info("LLM reply touched a blocked topic (%r) - fixed by %s", hit, blocked["fixed_by"])
            self.last_error, self.last_ok, self.last_model = None, time.time(), model
            self.last_latency_s = round(time.monotonic() - t0, 2)
            out = truncate_bytes(text, ctx.max_bytes)
            if cid:
                ns = lambda k: round(data[k] / 1e9, 3) if isinstance(data.get(k), (int, float)) else None  # noqa: E731
                self.call_log.update(cid, status="ok", http_status=http_status, latency_s=self.last_latency_s,
                                     done_time=time.time(), response=text, reply=out, stats={
                                         "total_s": ns("total_duration"), "load_s": ns("load_duration"),
                                         "prompt_tokens": data.get("prompt_eval_count"),
                                         "prompt_s": ns("prompt_eval_duration"),
                                         "reply_tokens": data.get("eval_count"), "reply_s": ns("eval_duration"),
                                         "done_reason": data.get("done_reason"),
                                         "trimmed": out != " ".join(text.split()),
                                         "bytes": len(out.encode()), "raw_bytes": len(text.encode()),
                                         "retry": retry, "blocked": blocked})
            return out
        except urllib.error.HTTPError as e:
            http_status = e.code
            detail = e.read().decode("utf-8", "replace")[:200]
            self.last_error = f"HTTP {e.code}: {detail or e.reason}"
        except urllib.error.URLError as e:
            self.last_error = f"Ollama not reachable at {self._host()} ({e.reason}). Is Ollama running?"
        except Exception as e:
            self.last_error = str(e) or e.__class__.__name__
        self._resolved = None  # re-check installed models next time
        log.warning("Ollama reply failed: %s", self.last_error)
        if cid:
            self.call_log.update(cid, status="error", http_status=http_status, error=self.last_error,
                                 latency_s=round(time.monotonic() - t0, 2), done_time=time.time())
        return None

    def status(self) -> dict:
        return {"last_error": self.last_error, "last_ok": self.last_ok, "last_latency_s": self.last_latency_s,
                "model": self.last_model}

    @staticmethod
    def list_models(host: str) -> list[str]:
        with urllib.request.urlopen(f"{host.rstrip('/')}/api/tags", timeout=5) as r:
            return [m["name"] for m in json.loads(r.read()).get("models", [])]
