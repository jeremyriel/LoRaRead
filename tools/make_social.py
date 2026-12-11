"""Social preview cards for LoRaRead.

Writes PNG cards to assets/social/:
  github-social-preview.png  1280x640  GitHub repo Settings -> Social preview
  og-overview.png            1200x630  default og:image / twitter:image
  og-llm.png, og-health.png, og-network.png, og-private.png   1200x630 feature cards

Each card is an HTML page in the brand style (logo "signal", bg #0f1418, accent #67e8a5, text #e6eef3, Segoe UI 800/300)
with crops of the demo-mode screenshots in docs/screenshots/ (never real data, D21). Rendered with headless Edge/Chrome.

    python tools/make_social.py            # all cards
    python tools/make_social.py og-llm     # one card (name without .png)
    python tools/make_social.py --html     # also keep the HTML sources in assets/social/src/ for tweaking
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "social"
SHOTS = ROOT / "docs" / "screenshots"
REPO = "github.com/jeremyriel/LoRaRead"

# same geometry as assets/icon.svg and the header glyph in index.html
GLYPH = ('<svg viewBox="26 26 204 204" class="{cls}" aria-hidden="true"><circle cx="128" cy="128" r="22" fill="#67e8a5"/>'
         '<path d="M164.8,87.1 A55,55 0 0 1 164.8,168.9 M91.2,87.1 A55,55 0 0 0 91.2,168.9 M189.6,59.6 A92,92 0 0 1 189.6,196.4 '
         'M66.4,59.6 A92,92 0 0 0 66.4,196.4" stroke="#67e8a5" stroke-width="14" fill="none" stroke-linecap="round"/></svg>')

CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { width: %(w)dpx; height: %(h)dpx; overflow: hidden; }
body { background: #0f1418; color: #e6eef3; font-family: "Segoe UI", system-ui, sans-serif; position: relative; }
.bg { position: absolute; inset: 0;
  background:
    radial-gradient(ellipse 60%% 70%% at 100%% 100%%, rgba(103,232,165,.13), transparent 70%%),
    radial-gradient(ellipse 45%% 55%% at 0%% 0%%, rgba(63,182,255,.07), transparent 70%%),
    linear-gradient(rgba(255,255,255,.025) 1px, transparent 1px) 0 0 / 40px 40px,
    linear-gradient(90deg, rgba(255,255,255,.025) 1px, transparent 1px) 0 0 / 40px 40px; }
.waves { position: absolute; opacity: .07; }
.left { position: absolute; z-index: 2; }
.brand { display: flex; align-items: center; gap: 16px; }
.brand .g { width: 64px; height: 64px; }
.wm { font-size: 54px; line-height: 1; letter-spacing: -1.5px; white-space: nowrap; }
.wm b { font-weight: 800; color: #67e8a5; } .wm span { font-weight: 300; }
.kicker { display: inline-block; margin-top: 30px; font-size: 15px; font-weight: 700; letter-spacing: 2.4px; text-transform: uppercase;
  color: #67e8a5; border: 1.5px solid #2d6b4c; background: rgba(103,232,165,.08); border-radius: 99px; padding: 5px 14px; }
h1 { margin-top: 16px; font-size: 50px; line-height: 1.04; font-weight: 800; letter-spacing: -1.6px; }
h1 em { font-style: normal; color: #67e8a5; }
.sub { margin-top: 14px; font-size: 21px; line-height: 1.35; color: #a9b8c2; font-weight: 400; }
ul { list-style: none; margin-top: 22px; display: grid; gap: 11px; }
li { position: relative; padding-left: 30px; font-size: 19px; line-height: 1.3; color: #e6eef3; }
li::before { content: ""; position: absolute; left: 2px; top: 6px; width: 14px; height: 14px; border-radius: 50%%;
  background: #67e8a5; box-shadow: 0 0 0 4px rgba(103,232,165,.18); }
li b { font-weight: 700; color: #fff; }
li code, .sub code { font-family: "Cascadia Mono", Consolas, monospace; font-size: .9em; color: #67e8a5; background: #1c252c;
  border: 1px solid #26323b; border-radius: 6px; padding: 0 6px; }
.chips { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 24px; }
.chip { font-size: 15px; font-weight: 600; color: #e6eef3; background: #1c252c; border: 1px solid #26323b; border-radius: 99px; padding: 5px 13px; }
.chip.a { background: #67e8a5; color: #0f1418; border-color: #67e8a5; }
.foot { position: absolute; z-index: 3; display: flex; align-items: center; gap: 10px; font-size: 18px; color: #a9b8c2; font-weight: 600; }
.foot svg { width: 22px; height: 22px; fill: #e6eef3; }
.foot .sep { color: #65767f; }
.shot { position: absolute; z-index: 1; border: 1px solid #33424d; border-radius: 14px; background-repeat: no-repeat;
  box-shadow: 0 30px 70px rgba(0,0,0,.55), 0 0 0 6px rgba(22,29,35,.9), 0 0 0 7px #26323b; }
.stat { position: absolute; z-index: 4; background: rgba(22,29,35,.96); border: 1px solid #2d6b4c; border-radius: 14px; padding: 12px 18px;
  box-shadow: 0 16px 40px rgba(0,0,0,.5); }
.stat .v { font-size: 34px; font-weight: 800; color: #67e8a5; letter-spacing: -1px; line-height: 1.05; }
.stat .l { font-size: 14px; color: #a9b8c2; font-weight: 600; margin-top: 2px; }
"""

GH_MARK = ('<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 '
           '0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 '
           '1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82'
           '.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 '
           '3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg>')


def waves(x: int, y: int, size: int) -> str:
    """The logo's radio waves, huge and faint, as a background motif."""
    return f'<div class="waves" style="left:{x}px;top:{y}px;width:{size}px;height:{size}px">{GLYPH.format(cls="")}</div>'


def shot(name: str, crop: tuple[int, int, int, int], left: int, top: int, scale: float, extra: str = "") -> str:
    """A framed crop (x, y, w, h in screenshot pixels) of docs/screenshots/<name>.png, shown at `scale`."""
    x, y, w, h = crop
    src = (SHOTS / f"{name}.png").as_uri()
    return (f'<div class="shot" style="left:{left}px;top:{top}px;width:{w * scale:.0f}px;height:{h * scale:.0f}px;'
            f'background-image:url({src});background-size:{1440 * scale:.0f}px auto;'
            f'background-position:-{x * scale:.0f}px -{y * scale:.0f}px;{extra}"></div>')


def brand(size: float = 1.0) -> str:
    style = f' style="zoom:{size}"' if size != 1 else ""
    return f'<div class="brand"{style}>{GLYPH.format(cls="g")}<div class="wm"><b>LoRa</b><span>Read</span></div></div>'


def foot(left: int, bottom: int, extra: str = "Open-Source (MIT)") -> str:
    return (f'<div class="foot" style="left:{left}px;bottom:{bottom}px">{GH_MARK}<span>{REPO}</span>'
            f'<span class="sep">·</span><span>{extra}</span></div>')


def page(w: int, h: int, body: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>LoRaRead card</title>'
            f'<style>{CSS % {"w": w, "h": h}}</style></head><body><div class="bg"></div>{body}</body></html>')


# ---------------------------------------------------------------- cards

def github_social_preview() -> tuple[int, int, str]:
    # GitHub shows this at 2:1 and crops nothing, but small thumbnails favour big type: keep the left column bold.
    body = (
        waves(-140, 330, 520)
        + shot("nodes", (0, 100, 1000, 760), 680, 50, 0.62)
        + shot("dashboard", (728, 596, 696, 410), 820, 385, 0.62)
        + '<div class="left" style="left:64px;top:64px;width:600px">'
        + brand(1.12)
        + '<h1 style="margin-top:34px;font-size:50px">Your Meshtastic Radio<br><em>is Now a Base Station</em></h1>'
        + '<ul style="margin-top:26px">'
          '<li><b>Logs</b> every message, node &amp; packet</li>'
          '<li><b>Answers DMs</b> with presets or local LLM</li>'
          '<li><b>Watches your nodes</b> with ping &amp; traceroute</li>'
          '<li><b>Dashboard, graph &amp; map</b> from any device</li></ul>'
        + '<div class="chips"><span class="chip a">Meshtastic over USB</span>'
          '<span class="chip">Windows · macOS · Linux</span></div></div>'
        + foot(64, 40)
    )
    return 1280, 640, page(1280, 640, body)


def og_overview() -> tuple[int, int, str]:
    body = (
        waves(-150, 360, 480)
        + shot("nodes", (0, 100, 1000, 760), 660, 50, 0.58)
        + shot("dashboard", (728, 596, 696, 410), 790, 370, 0.58)
        + '<div class="left" style="left:60px;top:54px;width:580px">'
        + brand()
        + '<h1 style="margin-top:34px;font-size:50px">Your Meshtastic Radio<br><em>is Now a Base Station</em></h1>'
        + '<ul>'
          '<li><b>Logs everything</b> it hears to SQLite</li>'
          '<li><b>Answers DMs</b> with presets or local LLM</li>'
          '<li><b>Link checks</b> with a 0–5 signal per node</li>'
          '<li><b>Live dashboard</b>, network graph &amp; map</li></ul></div>'
        + foot(60, 36)
    )
    return 1200, 630, page(1200, 630, body)


def og_llm() -> tuple[int, int, str]:
    body = (
        waves(-150, 360, 480)
        + shot("messages", (310, 112, 1114, 448), 592, 70, 0.62)
        + shot("llm-console", (16, 470, 1100, 170), 640, 380, 0.62)
        + '<div class="stat" style="left:960px;top:470px"><div class="v">~3 s</div><div class="l">from DM in to reply sent<br>llama3.2:1b, CPU only</div></div>'
        + '<div class="left" style="left:60px;top:54px;width:500px">'
        + brand(0.8)
        + '<div class="kicker">Local LLM replies</div>'
        + '<h1>Your radio<br><em>talks back.</em></h1>'
        + '<ul>'
          '<li>Answers <b>DMs only</b>, and only to the sender</li>'
          '<li>Runs on <b>your machine</b> via Ollama</li>'
          '<li>Guard rails, history &amp; <b>canned fallback</b></li>'
          '<li>Every model call in a <b>live console</b></li></ul></div>'
        + foot(60, 36)
    )
    return 1200, 630, page(1200, 630, body)


def og_health() -> tuple[int, int, str]:
    body = (
        waves(-150, 360, 480)
        + shot("dashboard", (728, 240, 696, 760), 640, 40, 0.74)
        + '<div class="stat" style="left:520px;top:440px"><div class="v">every 30 min</div><div class="l">automatic ping or traceroute<br>for each of your nodes</div></div>'
        + '<div class="left" style="left:60px;top:54px;width:520px">'
        + brand(0.8)
        + '<div class="kicker">Mesh health</div>'
        + '<h1>Find the <em>weak hop</em><br>before it drops.</h1>'
        + '<ul>'
          '<li><b>0–5 signal</b> from the weakest hop, both ways</li>'
          '<li>End-to-end <b>ping</b> with round-trip time</li>'
          '<li><b>Offline &amp; low-battery</b> alerts</li>'
          '<li>DM <code>status</code> from the field for a readout</li></ul></div>'
        + foot(60, 36)
    )
    return 1200, 630, page(1200, 630, body)


def og_network() -> tuple[int, int, str]:
    body = (
        waves(-150, 360, 480)
        + shot("map", (16, 154, 1000, 690), 600, 40, 0.6)
        + shot("network-graph", (420, 210, 640, 640), 880, 250, 0.5)
        + '<div class="left" style="left:60px;top:54px;width:500px">'
        + brand(0.8)
        + '<div class="kicker">See the network</div>'
        + '<h1>Who hears whom,<br><em>and how well.</em></h1>'
        + '<ul>'
          '<li><b>Map</b> on OpenStreetMap with trails</li>'
          '<li><b>Network graph</b> of RF, relay &amp; traceroute links</li>'
          '<li>Every node: <b>SNR, RSSI, hops, distance, battery</b></li>'
          '<li>Export chats to <b>MD, CSV, Word, PDF</b></li></ul></div>'
        + foot(60, 36)
    )
    return 1200, 630, page(1200, 630, body)


def og_private() -> tuple[int, int, str]:
    body = (
        waves(-150, 360, 480)
        + shot("radio", (16, 114, 1408, 510), 600, 60, 0.56)
        + '<div class="stat" style="left:600px;top:390px"><div class="v">localhost + Tailscale</div><div class="l">the only addresses it listens on</div></div>'
        + '<div class="stat" style="left:740px;top:492px;border-color:#33424d"><div class="v" style="color:#e6eef3;font-size:26px">Windows · macOS · Linux</div>'
          '<div class="l">its own app window · Raspberry Pi works too</div></div>'
        + '<div class="left" style="left:60px;top:54px;width:520px">'
        + brand(0.8)
        + '<div class="kicker">Always on · private</div>'
        + '<h1>Set it up once.<br><em>It keeps listening.</em></h1>'
        + '<ul>'
          '<li><b>Starts at login</b>, keeps the PC awake</li>'
          '<li><b>Auto-reconnects</b> and logs coverage gaps</li>'
          '<li><b>Every radio setting</b> over USB, lockout-safe</li>'
          '<li><b>No cloud, no account</b>, data stays local</li></ul></div>'
        + foot(60, 36)
    )
    return 1200, 630, page(1200, 630, body)


CARDS = {
    "github-social-preview": github_social_preview,
    "og-overview": og_overview,
    "og-llm": og_llm,
    "og-health": og_health,
    "og-network": og_network,
    "og-private": og_private,
}


def find_browser() -> str | None:
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if Path(p).exists():
            return p
    return shutil.which("chromium") or shutil.which("google-chrome") or shutil.which("msedge")


def render(html: Path, png: Path, w: int, h: int, browser: str) -> None:
    profile = tempfile.mkdtemp(prefix="loraread-card-")   # own profile: never attaches to a running browser
    png.unlink(missing_ok=True)
    proc = subprocess.Popen([browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--window-size={w},{h}",
                             "--force-device-scale-factor=1", "--allow-file-access-from-files", f"--user-data-dir={profile}",
                             "--no-first-run", "--no-default-browser-check", "--virtual-time-budget=3000",
                             f"--screenshot={png}", html.as_uri()],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(120):            # headless Edge sometimes lingers after writing the file: wait for the PNG
        if proc.poll() is not None or (png.exists() and png.stat().st_size > 0):
            break
        time.sleep(0.5)
    time.sleep(0.5)
    if proc.poll() is None:
        proc.kill()
    shutil.rmtree(profile, ignore_errors=True)
    if not png.exists():
        print(f"  ! no PNG for {png.name}")
        return
    try:                            # PNGs straight from the browser are large; re-save optimised (GitHub's limit is 1 MB)
        from PIL import Image
        Image.open(png).convert("RGB").save(png, optimize=True)
    except ImportError:
        pass
    print(f"  {png.relative_to(ROOT)}  {w}x{h}  {png.stat().st_size // 1024} KB")


def main() -> None:
    names = [a for a in sys.argv[1:] if not a.startswith("--")] or list(CARDS)
    keep_html = "--html" in sys.argv
    browser = find_browser()
    if not browser:
        sys.exit("No Edge/Chrome found.")
    OUT.mkdir(parents=True, exist_ok=True)
    src = OUT / "src" if keep_html else Path(tempfile.mkdtemp(prefix="loraread-cards-"))
    src.mkdir(parents=True, exist_ok=True)
    for name in names:
        w, h, html = CARDS[name]()
        f = src / f"{name}.html"
        f.write_text(html, encoding="utf-8")
        render(f, OUT / f"{name}.png", w, h, browser)
    if not keep_html:
        shutil.rmtree(src, ignore_errors=True)


if __name__ == "__main__":
    main()
