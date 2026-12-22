"""Startup configuration (config.toml). Runtime-tunable settings live in the DB (see db.Settings)."""
from __future__ import annotations

import copy
import shutil
import tomllib
from pathlib import Path

from . import ROOT

DEFAULTS: dict = {
    "web": {
        "port": 39517,
        "bind_localhost": True,
        "bind_tailscale": True,
        "bind_lan": False,
        "extra_hosts": [],
        "open_browser": True,
        "ui_mode": "app",
        "tray": True,
    },
    "radio": {
        "port": "",               # older single-port setting; meshtastic_port / meshcore_port are clearer
        "firmware": "auto",
        "meshtastic_port": "",    # "" = find it: each likely port is asked what firmware it runs
        "meshcore_port": "",
        "send_interval_s": 3.0,
        "reconnect_max_s": 30,
        "nodedb_sync_s": 60,
        "sleep_detect_s": 30,
        "stale_link_s": 600,
    },
    "power": {"prevent_sleep": True},
    "manual": {"idle_timeout_s": 600},
    "storage": {"db_path": "data/loraread.db", "meshcore_db_path": "data/meshcore.db", "export_dir": "exports"},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: Path | None = None) -> dict:
    path = path or ROOT / "config.toml"
    if not path.exists():
        example = ROOT / "config.example.toml"
        if example.exists():
            shutil.copyfile(example, path)
    data = {}
    if path.exists():
        with open(path, "rb") as f:
            data = tomllib.load(f)
    return _merge(DEFAULTS, data)


def resolve(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else ROOT / path
