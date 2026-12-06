"""Take the README / user-guide screenshots from demo mode (simulated data only).

    python -m loraread --demo --no-browser          # in one terminal (serves http://127.0.0.1:39518)
    python -X utf8 tools/screenshots.py              # in another -> docs/screenshots/*.png

Drives headless Edge/Chrome over the DevTools protocol with a throwaway profile. Needs the `websockets` package,
which is already installed with LoRaRead's requirements. Reports any JavaScript errors the page throws.
"""
from __future__ import annotations

import asyncio
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websockets

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "screenshots"
BASE = "http://127.0.0.1:39518/"
W, H = 1440, 900
DEBUG_PORT = 39623

# name, tab, JavaScript to run after the tab is shown, seconds to wait, page height (None = viewport)
SHOTS = [
    ("dashboard", "dashboard", "", 2.5, 1250),
    ("messages", "messages", "S.conv='dm:!de307011'; loadConvs(); loadThread();", 2.0, None),
    ("llm-console", "llm", "", 2.0, None),
    ("nodes", "nodes", "", 2.0, None),
    ("node-card", "nodes", "openNode('!de301a2b')", 2.5, None),
    ("network-graph", "graph", "", 5.0, None),
    ("map", "map", "", 6.0, None),
    ("export", "export", "", 1.5, None),
    ("settings", "settings", "", 2.0, 1500),
    ("radio", "radio", "", 3.0, 1300),
    ("flash", "flash", "", 2.0, 1200),
    ("about", "about", "", 1.5, None),
]


def find_browser() -> str:
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"):
        if Path(p).exists():
            return p
    for name in ("chromium", "google-chrome", "microsoft-edge", "msedge"):
        if shutil.which(name):
            return shutil.which(name)
    sys.exit("No Edge/Chrome/Chromium found.")


class Page:
    def __init__(self, ws) -> None:
        self.ws, self.n, self.errors = ws, 0, []

    async def send(self, method: str, **params):
        self.n += 1
        my = self.n
        await self.ws.send(json.dumps({"id": my, "method": method, "params": params}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("method") == "Runtime.exceptionThrown":
                d = msg["params"]["exceptionDetails"]
                self.errors.append((d.get("exception") or {}).get("description") or d.get("text"))
            if msg.get("id") == my:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    async def js(self, expr: str):
        # wrapped in an IIFE so repeated runs never redeclare top-level names
        r = await self.send("Runtime.evaluate", expression=f"(() => {{ {expr} }})()", awaitPromise=True)
        return (r.get("result") or {}).get("value")


async def run() -> int:
    try:
        urllib.request.urlopen(BASE + "api/status", timeout=3)
    except OSError:
        sys.exit(f"LoRaRead demo isn't answering at {BASE}. Start it with: python -m loraread --demo --no-browser")
    OUT.mkdir(parents=True, exist_ok=True)
    profile = tempfile.mkdtemp(prefix="loraread-shots-")
    browser = subprocess.Popen([find_browser(), "--headless=new", "--disable-gpu", "--hide-scrollbars",
                                f"--remote-debugging-port={DEBUG_PORT}", f"--user-data-dir={profile}",
                                "--no-first-run", "--no-default-browser-check", f"--window-size={W},{H}", "about:blank"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json", timeout=2))
                page_t = next(t for t in targets if t["type"] == "page")
                break
            except (OSError, StopIteration):
                time.sleep(0.5)
        else:
            sys.exit("Browser didn't start.")
        async with websockets.connect(page_t["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            p = Page(ws)
            await p.send("Runtime.enable")
            await p.send("Page.enable")
            for name, tab, script, wait, height in SHOTS:
                await p.send("Emulation.setDeviceMetricsOverride", width=W, height=height or H, deviceScaleFactor=1, mobile=False)
                await p.send("Page.navigate", url=f"{BASE}?shot={name}#{tab}")   # new query = real page load
                await asyncio.sleep(2.0)
                await p.js("if (typeof closeDrawer === 'function') closeDrawer(); return 1;")
                if script:
                    await p.js(script + "; return 1;")
                await asyncio.sleep(wait)
                shot = await p.send("Page.captureScreenshot", format="png", captureBeyondViewport=False)
                (OUT / f"{name}.png").write_bytes(base64.b64decode(shot["data"]))
                print(f"  {name}.png")
            if p.errors:
                print("JavaScript errors:")
                for e in p.errors:
                    print("  -", e)
                return 1
    finally:
        browser.kill()
        shutil.rmtree(profile, ignore_errors=True)
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
