"""Desktop integration: standalone app window (no browser tabs), login autostart, shortcuts, icon.

The UI opens as a chromeless "app" window (Edge/Chrome --app mode) that looks like its own program in the
taskbar. Closing the window does NOT stop logging - LoRaRead keeps running in the background; open it again
from the shortcut, or stop it from Settings -> Stop LoRaRead.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

from . import ROOT

log = logging.getLogger(__name__)
APP_ID = "LoRaRead"
ICON_ICO = ROOT / "assets" / "loraread.ico"
ICON_PNG = ROOT / "assets" / "loraread.png"


# ---------------------------------------------------------------- app window
def _browser_candidates() -> list[str]:
    if sys.platform == "win32":
        pf = [os.environ.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData")]
        rel = [r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe",
               r"BraveSoftware\Brave-Browser\Application\brave.exe"]
        return [str(Path(b) / r) for r in rel for b in pf if b]
    if sys.platform == "darwin":
        return ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/Applications/Chromium.app/Contents/MacOS/Chromium",
                "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"]
    return [p for p in (shutil.which(n) for n in ("microsoft-edge", "google-chrome", "chromium", "chromium-browser",
                                                  "brave-browser")) if p]


def open_app_window(url: str, size: str = "1440,920") -> str:
    """Open the UI in a standalone app window. Falls back to a normal browser tab."""
    for exe in _browser_candidates():
        if exe and os.path.exists(exe):
            try:
                kw = {"creationflags": 0x00000008} if sys.platform == "win32" else {"start_new_session": True}  # DETACHED
                subprocess.Popen([exe, f"--app={url}", f"--window-size={size}"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
                return f"app window via {Path(exe).name}"
            except Exception as e:
                log.debug("app window via %s failed: %s", exe, e)
    webbrowser.open(url)
    return "browser tab (no Edge/Chrome found for app mode)"


# ---------------------------------------------------------------- icon
def ensure_icon() -> Path | None:
    if ICON_ICO.exists():
        return ICON_ICO
    try:
        from PIL import Image, ImageDraw

        ICON_ICO.parent.mkdir(parents=True, exist_ok=True)
        s = 256
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([8, 8, s - 8, s - 8], radius=56, fill=(15, 20, 24, 255))
        g = (103, 232, 165, 255)
        c = s // 2
        d.ellipse([c - 22, c - 22, c + 22, c + 22], fill=g)
        for r, w in ((56, 14), (92, 14)):
            box = [c - r, c - r, c + r, c + r]
            d.arc(box, 135, 225, fill=g, width=w)
            d.arc(box, -45, 45, fill=g, width=w)
        img.save(ICON_PNG)
        img.save(ICON_ICO, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
        return ICON_ICO
    except Exception as e:
        log.debug("icon generation failed: %s", e)
        return None


# ---------------------------------------------------------------- launch command
def _launch_target() -> tuple[str, list[str]]:
    """The no-console command that starts LoRaRead (and opens its window)."""
    venv = ROOT / ".venv"
    if sys.platform == "win32":
        exe = venv / "Scripts" / "pythonw.exe"
        if not exe.exists():
            exe = Path(sys.executable).with_name("pythonw.exe")
    else:
        exe = venv / "bin" / "python"
        if not exe.exists():
            exe = Path(sys.executable)
    return str(exe), ["-m", "loraread"]


# ---------------------------------------------------------------- Windows shortcuts
def _startup_dir_win() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def _desktop_dir_win() -> Path:
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                             capture_output=True, text=True, timeout=15).stdout.strip()
        if out:
            return Path(out)
    except Exception:
        pass
    return Path.home() / "Desktop"


def _make_lnk(path: Path, extra_args: str = "") -> None:
    exe, args = _launch_target()
    icon = ensure_icon()

    def q(s: str) -> str:
        return s.replace("'", "''")

    ps = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}');"
        "$s.TargetPath='{exe}';$s.Arguments='{args}';$s.WorkingDirectory='{wd}';"
        "$s.Description='LoRaRead - Meshtastic logger';{icon}$s.Save()"
    ).format(lnk=q(str(path)), exe=q(exe), args=q(" ".join(args + ([extra_args] if extra_args else []))),
             wd=q(str(ROOT)), icon=f"$s.IconLocation='{q(str(icon))}';" if icon else "")
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                       capture_output=True, text=True, timeout=30)
    if r.returncode != 0 or not path.exists():
        raise RuntimeError(f"could not create shortcut: {r.stderr.strip() or r.stdout.strip()}")


# ---------------------------------------------------------------- autostart (all platforms)
def _autostart_path() -> Path:
    if sys.platform == "win32":
        return _startup_dir_win() / f"{APP_ID}.lnk"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "LaunchAgents" / "com.loraread.app.plist"
    return Path.home() / ".config" / "autostart" / "loraread.desktop"


def autostart_enabled() -> bool:
    return _autostart_path().exists()


def enable_autostart() -> Path:
    path = _autostart_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    exe, args = _launch_target()
    if sys.platform == "win32":
        _make_lnk(path)
    elif sys.platform == "darwin":
        argv = "".join(f"<string>{a}</string>" for a in [exe, *args])
        path.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>com.loraread.app</string>
<key>ProgramArguments</key><array>{argv}</array>
<key>WorkingDirectory</key><string>{ROOT}</string>
<key>RunAtLoad</key><true/>
</dict></plist>
""")
    else:
        path.write_text(f"[Desktop Entry]\nType=Application\nName=LoRaRead\nExec=\"{exe}\" {' '.join(args)}\n"
                        f"Path={ROOT}\nIcon={ICON_PNG}\nX-GNOME-Autostart-enabled=true\n")
    return path


def disable_autostart() -> None:
    p = _autostart_path()
    if p.exists():
        p.unlink()


def create_desktop_shortcut() -> Path:
    if sys.platform == "win32":
        path = _desktop_dir_win() / f"{APP_ID}.lnk"
        _make_lnk(path)
        return path
    if sys.platform.startswith("linux"):
        exe, args = _launch_target()
        path = Path.home() / "Desktop" / "loraread.desktop"
        path.write_text(f"[Desktop Entry]\nType=Application\nName=LoRaRead\nExec=\"{exe}\" {' '.join(args)}\n"
                        f"Path={ROOT}\nIcon={ICON_PNG}\nTerminal=false\n")
        path.chmod(0o755)
        return path
    raise RuntimeError("On macOS use run_loraread.command (double-click) or add it to Login Items.")
