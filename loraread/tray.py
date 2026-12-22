"""System tray (Windows notification area) / menu bar (macOS) icon.

Shows that LoRaRead is running in the background after its window is closed, and gives one-click access to
the window, the browser view, start-at-login and Quit. Needs pystray (Windows/macOS only in requirements.txt);
without it LoRaRead runs exactly as before, just with no tray icon.

pystray must own the main thread on macOS, so when the tray is on, __main__ runs the web server in a
background thread and calls Tray.run() on the main thread.
"""
from __future__ import annotations

import logging
import sys
import threading
import webbrowser
from typing import Callable

from . import APP_NAME, ROOT

log = logging.getLogger(__name__)

RADIO_TEXT = {
    "starting": "starting",
    "no_device": "no radio plugged in",
    "connecting": "connecting...",
    "connected": "connected",
    "error": "error",
}


def available() -> bool:
    try:
        import pystray  # noqa: F401
        from PIL import Image  # noqa: F401
        return True
    except Exception as e:  # ImportError, or no display backend on Linux
        log.info("tray icon unavailable: %s", e)
        return False


def _image():
    from PIL import Image

    for p in (ROOT / "assets" / "loraread.png", ROOT / "loraread" / "web" / "static" / "icon-192.png"):
        if p.exists():
            img = Image.open(p).convert("RGBA")
            # Windows tray icons are 16-32 px; macOS menu bar ~22 pt. pystray scales, but a smaller source looks crisper.
            return img.resize((64, 64), Image.LANCZOS)
    img = Image.new("RGBA", (64, 64), (15, 20, 24, 255))
    return img


class Tray:
    def __init__(self, core, url: str, open_window: Callable[[], None], on_quit: Callable[[], None]) -> None:
        self.core = core
        self.url = url
        self._open_window = open_window
        self._on_quit = on_quit
        self._icon = None
        self._unsub = None

    # -------------------------------------------------------------- state
    def _radios(self) -> dict:
        stacks = getattr(self.core, "stacks", None) or {"meshtastic": self.core}
        return {net: st.radio for net, st in stacks.items()}

    def _radio_state(self, net: str | None = None) -> str:
        try:
            radio = self._radios()[net] if net else self.core.radio
            return RADIO_TEXT.get(radio.state, radio.state)
        except Exception:
            return "unknown"

    def _title(self) -> str:
        from .backends import NETWORK_NAMES

        demo = " (demo)" if self.core.cfg.get("demo") else ""
        radios = ", ".join(f"{NETWORK_NAMES.get(n, n)} {self._radio_state(n)}" for n in self._radios())
        return f"{APP_NAME}{demo} - {radios}"

    def _on_event(self, evt: dict) -> None:
        if evt.get("type") == "radio" and self._icon is not None:
            try:
                self._icon.title = self._title()
                self._icon.update_menu()
            except Exception:
                log.debug("tray refresh failed", exc_info=True)

    def _names(self) -> list[tuple[str, str]]:
        from .backends import NETWORK_NAMES
        return [(n, NETWORK_NAMES.get(n, n)) for n in self._radios()]

    # -------------------------------------------------------------- actions
    def _open(self, *_):
        threading.Thread(target=self._open_window, daemon=True).start()

    def _browser(self, *_):
        webbrowser.open(self.url)

    def _autostart_on(self, *_) -> bool:
        from . import desktop
        return desktop.autostart_enabled()

    def _toggle_autostart(self, *_):
        from . import desktop
        try:
            desktop.disable_autostart() if desktop.autostart_enabled() else desktop.enable_autostart()
        except Exception as e:
            log.warning("autostart toggle failed: %s", e)
            self.notify(f"Could not change start-at-login: {e}")

    def _quit(self, *_):
        log.info("quit requested from the tray")
        self._on_quit()

    # -------------------------------------------------------------- lifecycle
    def notify(self, message: str) -> None:
        try:
            if self._icon is not None and getattr(self._icon, "HAS_NOTIFICATION", False):
                self._icon.notify(message, APP_NAME)
        except Exception:
            pass

    def run(self) -> None:
        """Blocks until stop() is called. Call on the main thread."""
        import pystray
        from pystray import Menu, MenuItem as Item

        menu = Menu(
            Item(f"Open {APP_NAME}", self._open, default=True),
            Item("Open in browser", self._browser),
            Menu.SEPARATOR,
            *[Item(lambda _, n=net: f"{name}: {self._radio_state(n)}", None, enabled=False)
              for net, name in self._names()],
            Item("Start at login", self._toggle_autostart, checked=self._autostart_on),
            Menu.SEPARATOR,
            Item(f"Quit {APP_NAME}", self._quit),
        )
        self._icon = pystray.Icon(APP_NAME, _image(), self._title(), menu)
        self._unsub = self.core.bus.subscribe(self._on_event)

        def setup(icon):
            icon.visible = True
            if sys.platform == "darwin":
                _hide_dock_icon()

        self._icon.run(setup=setup)

    def stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                log.debug("tray stop failed", exc_info=True)


def _hide_dock_icon() -> None:
    """macOS: live in the menu bar only (no Python rocket in the Dock)."""
    try:
        import AppKit

        AppKit.NSApplication.sharedApplication().setActivationPolicy_(
            AppKit.NSApplicationActivationPolicyAccessory)
    except Exception:
        log.debug("could not hide the Dock icon", exc_info=True)
