"""Entry point:  python -m loraread [options]

Runs the radio logger + web UI and opens the UI in its own app window. If LoRaRead is already running,
it just opens another window onto the running instance (single instance).
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import signal
import sys
import threading
import time
import urllib.request

from . import APP_NAME, ROOT, __version__
from .config import load


def _fix_stdio() -> None:
    """pythonw.exe (no console) has sys.stdout/stderr = None; some libraries print() and would crash."""
    log_dir = ROOT / "data"
    log_dir.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        f = open(log_dir / "console.log", "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = f
        if sys.stderr is None:
            sys.stderr = f


def _setup_logging(debug: bool, name: str = "loraread.log") -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    fh = logging.handlers.RotatingFileHandler(ROOT / "data" / name, maxBytes=2_000_000, backupCount=3,
                                              encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if sys.stderr is not None and getattr(sys.stderr, "isatty", lambda: False)():
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S"))
        root.addHandler(sh)
    for noisy in ("meshtastic", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.DEBUG if debug else logging.WARNING)
    # never DEBUG, even with --debug: at that level the MeshCore library logs message text, and a repeater's
    # answer to a remote "password" command echoes the new password
    logging.getLogger("meshcore").setLevel(logging.INFO)


def _running_instance(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=2) as r:
            return json.loads(r.read()).get("app") == APP_NAME
    except Exception:
        return False


def _open_ui(cfg: dict, port: int, wait: bool) -> None:
    from .desktop import open_app_window

    url = f"http://127.0.0.1:{port}/"
    if wait:  # give the server a moment to come up
        for _ in range(40):
            if _running_instance(port):
                break
            time.sleep(0.25)
    mode = cfg["web"].get("ui_mode", "app")
    if mode == "browser":
        import webbrowser

        webbrowser.open(url)
        how = "browser tab"
    else:
        how = open_app_window(url)
    logging.getLogger(APP_NAME).info("UI opened: %s", how)


def _fresh_demo_db(cfg: dict) -> None:
    """Demo data is relative to "now", so start from an empty demo database each time."""
    from .config import resolve

    for key in ("db_path", "meshcore_db_path"):
        path = resolve(cfg["storage"][key])
        for suffix in ("", "-wal", "-shm"):
            try:
                path.with_name(path.name + suffix).unlink(missing_ok=True)
            except OSError:
                pass  # another demo instance has it open: keep using it


def main(argv: list[str] | None = None) -> int:
    _fix_stdio()
    ap = argparse.ArgumentParser(prog="loraread", description=f"{APP_NAME} {__version__}")
    ap.add_argument("--headless", action="store_true", help="radio + logging only, no web UI")
    ap.add_argument("--port", type=int, help="web UI port (overrides config.toml)")
    ap.add_argument("--serial", help="serial port, e.g. COM5 (overrides auto-detect)")
    ap.add_argument("--no-browser", action="store_true", help="don't open the UI window")
    ap.add_argument("--no-tray", action="store_true", help="no system tray / menu bar icon")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--demo", action="store_true",
                    help="explore the UI with a simulated mesh (data/demo.db, rebuilt each start; no radio; port 39518)")
    ap.add_argument("--network", choices=("both", "meshtastic", "meshcore"),
                    help="which radios to run (default both; overrides config.toml); with --demo, which mesh to simulate")
    ap.add_argument("--install-autostart", action="store_true", help="start LoRaRead automatically at login")
    ap.add_argument("--remove-autostart", action="store_true", help="stop starting LoRaRead at login")
    ap.add_argument("--install-shortcut", action="store_true",
                    help="create desktop + Start Menu shortcuts (Windows) or LoRaRead.app (macOS)")
    args = ap.parse_args(argv)

    if args.install_autostart or args.remove_autostart or args.install_shortcut:
        from . import desktop

        if args.install_autostart:
            print("autostart:", desktop.enable_autostart())
        if args.remove_autostart:
            desktop.disable_autostart()
            print("autostart removed")
        if args.install_shortcut:
            print("shortcut:", desktop.create_desktop_shortcut())
        return 0

    _setup_logging(args.debug, "demo.log" if args.demo else "loraread.log")
    log = logging.getLogger(APP_NAME)
    cfg = load()
    if args.port:
        cfg["web"]["port"] = args.port
    if args.serial:
        cfg["radio"]["port"] = args.serial
    if args.network:
        cfg["radio"]["networks"] = ["meshtastic", "meshcore"] if args.network == "both" else [args.network]
    if args.demo:
        cfg["demo"] = True
        cfg["storage"]["db_path"] = "data/demo.db"
        cfg["storage"]["meshcore_db_path"] = "data/demo-meshcore.db"
        if not args.network:
            cfg["radio"]["networks"] = ["meshtastic", "meshcore"]
        cfg["radio"]["port"] = "none"  # never touch a real radio in demo mode
        cfg["radio"]["meshtastic_port"] = cfg["radio"]["meshcore_port"] = ""
        cfg["web"]["port"] = args.port or 39518   # next to, never on top of, a real instance
        cfg["web"]["bind_tailscale"] = cfg["web"]["bind_lan"] = False
        cfg["web"]["extra_hosts"] = []
        _fresh_demo_db(cfg)
    port = int(cfg["web"]["port"])
    want_ui = cfg["web"].get("open_browser", True) and not args.no_browser and not args.headless

    # single instance: if already running, just bring up a window onto it
    if not args.headless and _running_instance(port):
        log.info("LoRaRead is already running on port %d - opening its window", port)
        if want_ui:
            _open_ui(cfg, port, wait=False)
        return 0

    from .core import LoRaRead

    app = LoRaRead(cfg)
    if cfg.get("power", {}).get("prevent_sleep", True) and not args.demo:
        import atexit

        from .power import allow_sleep, prevent_sleep

        log.info("power: %s", prevent_sleep())
        atexit.register(allow_sleep)
    app.start()
    if args.demo:
        from . import demo, demo_meshcore

        for net, stack in app.stacks.items():
            (demo_meshcore if net == "meshcore" else demo).seed(stack)
    log.info("%s %s started (pid %d)", APP_NAME, __version__, os.getpid())

    if args.headless:
        stop = threading.Event()
        signal.signal(signal.SIGINT, lambda *a: stop.set())
        app.bus.subscribe(lambda e: e["type"] == "radio" and log.info("radio: %s", e["data"]))
        try:
            while not stop.wait(1):
                pass
        finally:
            app.stop()
        return 0

    from .net import bind_hosts
    from .web.server import build

    hosts = bind_hosts(cfg["web"])
    for h in hosts:
        log.info("web UI: http://%s:%d", "127.0.0.1" if h == "0.0.0.0" else h, port)
    try:
        server, socks = build(app, hosts, port)
        if want_ui:
            threading.Thread(target=_open_ui, args=(cfg, port, True), daemon=True).start()
        if cfg["web"].get("tray", True) and not args.no_tray:
            _serve_with_tray(app, cfg, port, server, socks)
        else:
            server.run(sockets=socks)
    finally:
        app.stop()
        log.info("%s stopped", APP_NAME)
    return 0


def _serve_with_tray(app, cfg: dict, port: int, server, socks) -> None:
    """Web server in a thread, tray icon on the main thread (macOS requires it). Falls back to no tray."""
    from . import tray

    if not tray.available():
        server.run(sockets=socks)
        return
    t = tray.Tray(app, f"http://127.0.0.1:{port}/", open_window=lambda: _open_ui(cfg, port, False),
                  on_quit=lambda: (app.bus.publish("shutdown", {}), setattr(server, "should_exit", True)))

    def run_server() -> None:
        try:
            server.run(sockets=socks)
        except BaseException:
            logging.getLogger(APP_NAME).exception("web server crashed")
        finally:
            t.stop()  # Stop LoRaRead in Settings, or a crash: take the tray icon down too

    th = threading.Thread(target=run_server, name="web", daemon=True)
    th.start()
    try:
        t.run()  # returns after Quit, or after the server stopped on its own
        server.should_exit = True
    except Exception:
        logging.getLogger(APP_NAME).exception("tray icon failed; running without it")
    th.join()


if __name__ == "__main__":
    sys.exit(main())
