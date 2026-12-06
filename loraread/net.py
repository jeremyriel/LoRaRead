"""Work out which addresses to bind the web UI to (localhost, Tailscale, LAN)."""
from __future__ import annotations

import ipaddress
import logging
import os
import shutil
import socket
import subprocess

log = logging.getLogger(__name__)
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def tailscale_ipv4() -> str | None:
    exe = shutil.which("tailscale")
    if exe is None:
        for cand in (r"C:\Program Files\Tailscale\tailscale.exe",
                     "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
            if os.path.exists(cand):
                exe = cand
                break
    if exe:
        try:
            out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=5).stdout.split()
            for ip in out:
                if ipaddress.ip_address(ip) in TAILSCALE_NET:
                    return ip
        except Exception as e:
            log.debug("tailscale ip failed: %s", e)
    # fallback: look for a local 100.64/10 address
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ipaddress.ip_address(ip) in TAILSCALE_NET:
                return ip
    except Exception:
        pass
    return None


def bind_hosts(web_cfg: dict) -> list[str]:
    if web_cfg.get("bind_lan"):
        return ["0.0.0.0"]
    hosts: list[str] = []
    if web_cfg.get("bind_localhost", True):
        hosts.append("127.0.0.1")
    if web_cfg.get("bind_tailscale", True):
        ts = tailscale_ipv4()
        if ts:
            hosts.append(ts)
    for h in web_cfg.get("extra_hosts") or []:
        if h not in hosts:
            hosts.append(h)
    return hosts or ["127.0.0.1"]
