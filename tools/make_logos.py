"""Generate the LoRaRead logo candidates (horizontal, 1200x300) in light and dark variants.

    python tools/make_logos.py            -> assets/logo/*.svg + assets/logo/index.html (preview sheet)
    python tools/make_logos.py --png      -> also renders PNGs with headless Edge/Chrome, and the app icon set
    python tools/make_logos.py --icons    -> only the app icon set (no candidate/README PNGs)

The chosen logo is candidate 1 ("signal"). Every run writes assets/logo-light.svg, assets/logo-dark.svg, the web UI's
static/logo.svg (dark) and static/icon.svg from it. The icon set (--png or --icons) renders assets/icon.svg to
assets/loraread.png + loraread.ico/.icns (desktop shortcut, macOS app) and static/favicon.ico, icon-192.png, icon-512.png,
apple-touch-icon.png (browser tab, Edge/Chrome app window and taskbar, phone home screen).

"light" = for light backgrounds (dark text), "dark" = for dark backgrounds (light text).
Text uses system font stacks so the SVGs stay small and need no font files.
"""
from __future__ import annotations

import math
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "logo"
STATIC = ROOT / "loraread" / "web" / "static"
W, H = 1200, 300

SANS = "'Segoe UI', 'Helvetica Neue', Helvetica, Arial, sans-serif"
ROUND = "'Nunito', 'Varela Round', 'Segoe UI', 'Helvetica Neue', Arial, sans-serif"
MONO = "'JetBrains Mono', 'Cascadia Code', Consolas, Menlo, 'DejaVu Sans Mono', monospace"

THEMES = {
    "light": {"text": "#13202a", "muted": "#5b6b77", "accent": "#12a35e", "accent2": "#1f8fd6", "panel": "#eef4f1", "line": "#c9d6cf"},
    "dark": {"text": "#e6eef3", "muted": "#8fa1ad", "accent": "#67e8a5", "accent2": "#3fb6ff", "panel": "#16201c", "line": "#2c3d35"},
}


def chirp(x0: float, y0: float, width: float, amp: float, f0: float = 1.2, f1: float = 7.0, steps: int = 240) -> str:
    """An up-chirp (frequency rises left to right), like a LoRa CSS symbol."""
    pts = []
    for i in range(steps + 1):
        t = i / steps
        phase = 2 * math.pi * (f0 * t + (f1 - f0) * t * t / 2)
        pts.append(f"{x0 + t * width:.1f},{y0 - amp * math.sin(phase):.1f}")
    return "M" + " L".join(pts)


def arcs(cx: float, cy: float, radii, spread: float = 50, side: str = "both") -> str:
    """Radio-wave arcs around (cx, cy). spread = half-angle in degrees."""
    out = []
    a = math.radians(spread)
    for r in radii:
        for sgn in ((1, -1) if side == "both" else ((1,) if side == "right" else (-1,))):
            x1, y1 = cx + sgn * r * math.cos(a), cy - r * math.sin(a)
            x2, y2 = cx + sgn * r * math.cos(a), cy + r * math.sin(a)
            sweep = 1 if sgn == 1 else 0
            out.append(f"M{x1:.1f},{y1:.1f} A{r},{r} 0 0 {sweep} {x2:.1f},{y2:.1f}")
    return " ".join(out)


def svg(body: str, title: str, w: int = W) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {H}" width="{w}" height="{H}" role="img" aria-label="{title}">'
            f"<title>{title}</title>{body}</svg>\n")


# ---------------------------------------------------------------- candidates
def c1_signal(t):
    """Signal: the app's radio glyph + bold 'LoRa' and light 'Read'."""
    g = (f'<circle cx="150" cy="150" r="22" fill="{t["accent"]}"/>'
         f'<path d="{arcs(150, 150, (55, 92), 48)}" stroke="{t["accent"]}" stroke-width="14" fill="none" stroke-linecap="round"/>')
    txt = (f'<text x="275" y="192" font-family="{SANS}" font-size="132" letter-spacing="-2">'
           f'<tspan font-weight="800" fill="{t["accent"]}">LoRa</tspan><tspan font-weight="300" fill="{t["text"]}">Read</tspan></text>')
    return svg(g + txt, "LoRaRead", 900)


def c2_mesh(t):
    """Mesh: five nodes with links, the base station highlighted, then the wordmark."""
    nodes = [(80, 95), (175, 60), (215, 170), (110, 225), (150, 140)]
    links = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 0), (4, 1), (4, 2), (4, 3)]
    g = "".join(f'<line x1="{nodes[a][0]}" y1="{nodes[a][1]}" x2="{nodes[b][0]}" y2="{nodes[b][1]}" stroke="{t["line"] if b != 4 and a != 4 else t["accent"]}" stroke-width="7" stroke-linecap="round"/>' for a, b in links)
    g += "".join(f'<circle cx="{x}" cy="{y}" r="{17}" fill="{t["accent2"]}"/>' for x, y in nodes[:4])
    g += f'<circle cx="150" cy="140" r="27" fill="{t["accent"]}"/><circle cx="150" cy="140" r="11" fill="{t["panel"]}"/>'
    txt = (f'<text x="290" y="180" font-family="{SANS}" font-size="118" font-weight="700" fill="{t["text"]}" letter-spacing="-1">'
           f'LoRa<tspan fill="{t["accent"]}">Read</tspan></text>'
           f'<text x="296" y="232" font-family="{SANS}" font-size="30" fill="{t["muted"]}" letter-spacing="6">MESHTASTIC BASE STATION</text>')
    return svg(g + txt, "LoRaRead", 930)


def c3_antenna(t):
    """Antenna: a mast with signal arcs, rounded wordmark."""
    g = (f'<path d="M150 120 L118 250 M150 120 L182 250 M128 210 L172 210 M136 175 L164 175" stroke="{t["text"]}" stroke-width="10" stroke-linecap="round" fill="none"/>'
         f'<circle cx="150" cy="112" r="16" fill="{t["accent"]}"/>'
         f'<path d="{arcs(150, 112, (45, 78), 42)}" stroke="{t["accent"]}" stroke-width="11" fill="none" stroke-linecap="round"/>')
    txt = (f'<text x="275" y="190" font-family="{ROUND}" font-size="128" font-weight="800" fill="{t["text"]}" letter-spacing="-1">'
           f'lora<tspan fill="{t["accent"]}">read</tspan></text>')
    return svg(g + txt, "LoRaRead", 880)


def c4_terminal(t):
    """Terminal: [LoRa]Read_ in monospace with a chirp underline."""
    txt = (f'<text x="70" y="175" font-family="{MONO}" font-size="120" font-weight="700" fill="{t["text"]}">'
           f'<tspan fill="{t["muted"]}">[</tspan><tspan fill="{t["accent"]}">LoRa</tspan><tspan fill="{t["muted"]}">]</tspan>Read</text>'
           f'<rect x="808" y="88" width="56" height="96" fill="{t["accent"]}" opacity=".85"/>')
    wave = f'<path d="{chirp(80, 238, 790, 14, 2, 14, 600)}" stroke="{t["accent2"]}" stroke-width="5" fill="none" stroke-linejoin="round"/>'
    return svg(txt + wave, "LoRaRead", 900)


def c5_chirp_badge(t):
    """Badge: a pill with a LoRa chirp, wordmark beside it."""
    pill = (f'<rect x="40" y="70" width="330" height="160" rx="80" fill="{t["panel"]}" stroke="{t["accent"]}" stroke-width="6"/>'
            f'<path d="{chirp(100, 150, 210, 38, 1, 5.5, 400)}" stroke="{t["accent"]}" stroke-width="9" fill="none" stroke-linecap="round" stroke-linejoin="round"/>')
    txt = (f'<text x="410" y="190" font-family="{SANS}" font-size="126" font-weight="700" fill="{t["text"]}" letter-spacing="-1.5">'
           f'LoRa<tspan font-weight="400" fill="{t["muted"]}">Read</tspan></text>')
    return svg(pill + txt, "LoRaRead", 960)


def app_icon() -> str:
    """App icon: the signal glyph of logo 1 on the app's dark rounded square."""
    t = THEMES["dark"]
    body = (f'<rect x="8" y="8" width="240" height="240" rx="56" fill="#0f1418"/>'
            f'<circle cx="128" cy="128" r="22" fill="{t["accent"]}"/>'
            f'<path d="{arcs(128, 128, (55, 92), 48)}" stroke="{t["accent"]}" stroke-width="14" fill="none" stroke-linecap="round"/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256" role="img" '
            f'aria-label="LoRaRead"><title>LoRaRead</title>{body}</svg>\n')


def banner() -> str:
    """README logo: logo 1 on the app's dark rounded panel, so one image reads well on light and dark pages
    (the GitHub mobile app ignores #gh-light-mode-only / #gh-dark-mode-only and HTML <img> paths)."""
    inner = c1_signal(THEMES["dark"])
    body = inner[inner.index("</title>") + 8:inner.rindex("</svg>")]
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 300" width="900" height="300" role="img" '
            'aria-label="LoRaRead"><title>LoRaRead</title>'
            '<rect x="2" y="2" width="896" height="296" rx="40" fill="#0f1418" stroke="#26323b" stroke-width="3"/>'
            f'<g transform="translate(-10 0)">{body}</g></svg>\n')


def render_icon(browser: str) -> None:
    """assets/icon.svg -> desktop icon (assets/loraread.png + .ico) and the web UI's icons (needs Pillow)."""
    from PIL import Image

    svg_path = ROOT / "assets" / "icon.svg"
    tmp = svg_path.with_suffix(".png")
    render_png(svg_path, browser, scale=2)           # -> assets/icon.png, 512 px
    big = Image.open(tmp).convert("RGBA")
    tmp.unlink()

    def at(px: int) -> Image.Image:
        return big if px == big.width else big.resize((px, px), Image.LANCZOS)

    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    at(256).save(ROOT / "assets" / "loraread.png")
    at(256).save(ROOT / "assets" / "loraread.ico", sizes=ico_sizes)
    at(512).save(ROOT / "assets" / "loraread.icns")  # macOS LoRaRead.app
    at(256).save(STATIC / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    at(512).save(STATIC / "icon-512.png")
    at(192).save(STATIC / "icon-192.png")
    # iOS fills transparent corners with black: give the home-screen icon a full square in the icon's colour
    sq = Image.new("RGBA", big.size, (15, 20, 24, 255))
    sq.alpha_composite(big)
    sq.convert("RGB").resize((180, 180), Image.LANCZOS).save(STATIC / "apple-touch-icon.png")


CANDIDATES = {
    "1-signal": c1_signal,
    "2-mesh": c2_mesh,
    "3-antenna": c3_antenna,
    "4-terminal": c4_terminal,
    "5-chirp-badge": c5_chirp_badge,
}


def preview_html() -> str:
    rows = []
    for name, fn in CANDIDATES.items():
        rows.append(f'<h2>{name}</h2><div class="pair"><div class="l"><img src="{name}-light.svg"></div>'
                    f'<div class="d"><img src="{name}-dark.svg"></div></div>')
    return ("<!doctype html><meta charset=utf-8><title>LoRaRead logo candidates</title>"
            "<style>body{font:15px system-ui;margin:24px;background:#888}h2{margin:28px 0 8px}"
            ".pair{display:grid;grid-template-columns:1fr 1fr;gap:12px}.pair div{padding:16px;border-radius:10px;text-align:center}"
            ".l{background:#fff}.d{background:#0d1117}img{width:90%}</style>"
            "<h1>LoRaRead logo candidates</h1><p>Left: GitHub light theme. Right: GitHub dark theme.</p>"
            + "".join(rows))


def find_browser() -> str | None:
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if Path(p).exists():
            return p
    return shutil.which("chromium") or shutil.which("google-chrome") or shutil.which("msedge")


def render_png(svg_path: Path, browser: str, scale: int = 1, png: Path | None = None) -> None:
    head = svg_path.read_text(encoding="utf-8").split(">")[0]          # the <svg ...> tag
    w = int(head.split('width="')[1].split('"')[0])
    h = int(head.split('height="')[1].split('"')[0])
    png = png or svg_path.with_suffix(".png")
    page = svg_path.with_suffix(".tmp.html")
    page.write_text(f"<html><body style='margin:0;background:transparent'><img src='{svg_path.name}' width={w} height={h}></body></html>")
    profile = tempfile.mkdtemp(prefix="loraread-shot-")   # own profile: never attaches to a running browser
    png.unlink(missing_ok=True)
    proc = subprocess.Popen([browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--window-size={w},{h}", f"--force-device-scale-factor={scale}",
                             f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
                             "--default-background-color=00000000", f"--screenshot={png}", page.as_uri()],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # headless Edge sometimes lingers after writing the file: wait for the PNG, not for the process
    for _ in range(120):
        if proc.poll() is not None or (png.exists() and png.stat().st_size > 0):
            break
        time.sleep(0.5)
    time.sleep(0.5)
    if proc.poll() is None:
        proc.kill()
    if not png.exists():
        print(f"  ! no PNG for {svg_path.name}")
    page.unlink()
    shutil.rmtree(profile, ignore_errors=True)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, fn in CANDIDATES.items():
        for theme, colors in THEMES.items():
            (OUT / f"{name}-{theme}.svg").write_text(fn(colors), encoding="utf-8")
    (OUT / "index.html").write_text(preview_html(), encoding="utf-8")
    (ROOT / "assets" / "icon.svg").write_text(app_icon(), encoding="utf-8")
    (STATIC / "icon.svg").write_text(app_icon(), encoding="utf-8")
    (ROOT / "assets" / "logo-banner.svg").write_text(banner(), encoding="utf-8")
    for theme, colors in THEMES.items():                 # the chosen logo, everywhere it is used
        (ROOT / "assets" / f"logo-{theme}.svg").write_text(c1_signal(colors), encoding="utf-8")
    (STATIC / "logo.svg").write_text(c1_signal(THEMES["dark"]), encoding="utf-8")
    if "--icons" in sys.argv:
        browser = find_browser()
        if not browser:
            sys.exit("No Edge/Chrome found for PNG export.")
        render_icon(browser)
    elif "--png" in sys.argv:
        browser = find_browser()
        if not browser:
            sys.exit("No Edge/Chrome found for PNG export.")
        for p in sorted(OUT.glob("*.svg")):
            render_png(p, browser)
        render_icon(browser)
        # README logo: PNG at 2x. GitHub doesn't reliably show relative SVGs (or <picture> srcset) in private repos.
        for name in ("logo-light", "logo-dark", "logo-banner"):
            render_png(ROOT / "assets" / f"{name}.svg", browser, scale=2)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
