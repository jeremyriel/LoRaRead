"""Keep the host awake while LoRaRead runs.

If the PC sleeps, the radio keeps receiving (and ACKs DMs to the sender!) but nothing reaches LoRaRead, so those
messages are lost. The request is per-process: it ends automatically when LoRaRead exits. The display may still
turn off; only *system* sleep is blocked.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys

log = logging.getLogger(__name__)

_proc: subprocess.Popen | None = None


def prevent_sleep() -> str:
    global _proc
    try:
        if sys.platform == "win32":
            import ctypes

            ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_AWAYMODE_REQUIRED = 0x80000000, 0x00000001, 0x00000040
            flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED
            if not ctypes.windll.kernel32.SetThreadExecutionState(flags):
                # away mode is not supported on every machine; fall back to plain system-required
                if not ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED):
                    return "failed"
            return "windows: system sleep blocked while LoRaRead runs"
        if sys.platform == "darwin" and shutil.which("caffeinate"):
            _proc = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
            return "macOS: caffeinate -i"
        if shutil.which("systemd-inhibit"):
            _proc = subprocess.Popen(["systemd-inhibit", "--what=sleep:idle", "--who=LoRaRead",
                                      "--why=Logging Meshtastic traffic", "--mode=block",
                                      "tail", "--pid", str(os.getpid()), "-f", "/dev/null"])
            return "linux: systemd-inhibit"
    except Exception as e:  # never fatal
        log.warning("could not prevent sleep: %s", e)
        return "failed"
    return "unsupported"


def allow_sleep() -> None:
    global _proc
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        if _proc is not None:
            _proc.terminate()
            _proc = None
    except Exception:
        pass
