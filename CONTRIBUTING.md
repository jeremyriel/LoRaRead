# Contributing to LoRaRead

Thanks for your interest! Bug reports, docs fixes and pull requests are all welcome.

## Development setup

```bash
git clone https://github.com/jeremyriel/LoRaRead.git
cd LoRaRead
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt      # macOS/Linux: .venv/bin/python
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -m loraread --demo                         # simulated mesh on http://127.0.0.1:39518
```

No radio is needed. The tests use a fake radio, clock and Ollama server, and `--demo` simulates a whole mesh.

## Layout

```
loraread/
  __main__.py     command line, single instance, logging
  core.py         wires everything together
  backends/       base.py (connect, watchdog, send queue), detect.py (which firmware), meshcore/ (MeshCore radio)
  radio.py        Meshtastic radio: connection, ACK tracking
  processor.py    packets -> database rows + live events
  dispatcher.py   whether and how to answer a DM (mode, reply filter, cooldown, MQTT) -> responder -> send queue
  responders/     canned.py, ollama.py (LLM), topics.py (blocked topics), base.py (interface for new reply brains)
  health.py       link checks: ping / traceroute, schedule, links between my nodes
  netstatus.py    network status for ★ nodes (commands + LLM context)
  radioconfig.py  read/write radio configuration over USB (descriptor driven)
  llmlog.py       LLM console log
  demo.py         simulated Meshtastic mesh + fake radio for --demo
  demo_meshcore.py  simulated MeshCore mesh (also used by the tests)
  db.py           SQLite schema and runtime settings
  web/            FastAPI app + no-build single-page UI (static/app.js, index.html, style.css; Leaflet + Cytoscape vendored)
tools/            screenshots.py (README images from demo mode), make_logos.py, make_release.py
docs/             user documentation
```

## Guidelines

- Keep the web UI **build-free** (plain JS/CSS, vendored libraries) and its URLs **relative**, so it works under any path prefix.
- Never auto-reply to channel broadcasts, and keep replies to DMs going only to the sender.
- Don't add settings that could lock users out of button-less radios.
- Add a test for behaviour changes (`tests/test_core.py`; see `conftest.py` for the fakes).
- UI changes: refresh the screenshots with `python -X utf8 tools/screenshots.py` while `--demo` is running.

## Adding a reply brain

Implement a responder with `reply(ctx: ReplyContext) -> str | None` (see `responders/base.py`). `ctx` carries the sender, the text and the
recent conversation. Wire it into `dispatcher.py` next to the canned and Ollama responders.

## Pull requests

Describe what changed and why, and include test output. Small, focused PRs are easiest to review.
