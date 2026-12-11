"""Run uvicorn bound to several addresses at once (localhost + Tailscale IP, etc.)."""
from __future__ import annotations

import logging
import socket
import sys

import uvicorn

from .app import create_app

log = logging.getLogger(__name__)


def _socket(host: str, port: int) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform != "win32":  # on Windows SO_REUSEADDR allows port hijacking; skip it
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((host, port))
    s.listen(128)
    s.set_inheritable(True)
    return s


def serve(core, hosts: list[str], port: int) -> None:
    server, socks = build(core, hosts, port)
    server.run(sockets=socks)


def build(core, hosts: list[str], port: int) -> tuple[uvicorn.Server, list[socket.socket]]:
    """Bind the sockets and make the server, without running it (so it can run in a thread)."""
    app = create_app(core, hosts, port)
    socks = []
    for h in hosts:
        try:
            socks.append(_socket(h, port))
        except OSError as e:
            log.error("could not bind %s:%d (%s)", h, port, e)
    if not socks:
        raise SystemExit(f"Could not bind any address on port {port}. Is LoRaRead already running?")
    config = uvicorn.Config(app, log_level="warning", ws_ping_interval=20, ws_ping_timeout=20)
    server = uvicorn.Server(config)
    app.state.server = server  # lets /api/shutdown stop it cleanly
    return server, socks
