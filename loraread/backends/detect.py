"""Which firmware does the board on a serial port run?

Asks in turn, and only believes a positive answer:
  meshcore    a MeshCore companion answers its "device query" frame ('>' + length + response code 13)
  meshtastic  a Meshtastic radio answers a config request with frames starting 0x94 0xC3
  repeater    MeshCore repeater / room server firmware answers its text console ("-> ...")
  None        nothing recognised (still booting, stalled, or something else) - the caller changes nothing
MeshCore goes first because Meshtastic ignores bytes that don't start with its own frame header.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

log = logging.getLogger(__name__)

MESHCORE_QUERY = b"<\x02\x00\x16\x03"    # CMD_DEVICE_QUERY, app protocol version 3
MESHCORE_DEVICE_INFO = 13
MESHTASTIC_MAGIC = b"\x94\xc3"


def _meshtastic_query() -> bytes:
    from meshtastic.protobuf import mesh_pb2

    body = mesh_pb2.ToRadio(want_config_id=0x4C52).SerializeToString()
    return MESHTASTIC_MAGIC + len(body).to_bytes(2, "big") + body


def is_meshcore_reply(data: bytes) -> bool:
    """A companion frame carrying the device info anywhere in data (boot text may come before it)."""
    i = data.find(b">")
    while i >= 0 and i + 3 < len(data):
        size = int.from_bytes(data[i + 1:i + 3], "little")
        if 20 <= size <= 300 and data[i + 3] == MESHCORE_DEVICE_INFO:   # the real frame is ~80 bytes
            return True
        i = data.find(b">", i + 1)
    return False


def _open_serial(port: str):
    import serial

    return serial.Serial(port, 115200, timeout=0.2, write_timeout=2)


def _ask(ser: Any, query: bytes, matches: Callable[[bytes], bool], seconds: float) -> bool:
    """Send query, resending each second (the board may still be booting), until matches() or time is up."""
    data = b""
    end = time.monotonic() + seconds
    next_send = 0.0
    while time.monotonic() < end:
        if time.monotonic() >= next_send:
            ser.write(query)
            next_send = time.monotonic() + 1.0
        data = (data + ser.read(512))[-4096:]
        if data and matches(data):
            return True
    return False


def detect_firmware(port: str, opener: Callable[[str], Any] = _open_serial, wait_s: float = 4.0) -> str | None:
    """'meshcore' | 'meshtastic' | 'repeater' | None. Raises if the port can't be opened (e.g. busy)."""
    ser = opener(port)
    try:
        if _ask(ser, MESHCORE_QUERY, is_meshcore_reply, wait_s):
            return "meshcore"
        if _ask(ser, _meshtastic_query(), lambda d: MESHTASTIC_MAGIC in d, wait_s):
            return "meshtastic"
        if _ask(ser, b"\rver\r", lambda d: b"->" in d, min(wait_s, 2.0)):
            return "repeater"
        return None
    finally:
        try:
            ser.close()
        except Exception:
            pass
