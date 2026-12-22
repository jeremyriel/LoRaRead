"""Set up a new MeshCore repeater plugged into this computer over USB.

Repeater firmware is not a companion radio: it has a text console. Each command ends with a carriage return, the
board echoes what was typed, then answers on a line starting "  -> ". The echo and the reply to `password` both
contain the password, so nothing read from the port is ever logged.

This is for the bench, before the repeater goes up. `admin.RemoteConsole` speaks the same commands over the air,
so `read()`, `validate()` and `apply()` work for a repeater that is already up too.
"""
from __future__ import annotations

import time
from typing import Any, Callable

from .config import BANDWIDTHS, PRESETS

PREFIX = b"\n  -> "      # at the start of a line, so text echoed back can't be taken for the reply
BAD_NAME_CHARS = "[]\\:,?*"      # the firmware refuses these in a node name
MAX_NAME = 31
MAX_PASSWORD = 15
MAX_TX = 22


class RepeaterError(RuntimeError):
    pass


def open_serial(port: str):
    import serial

    return serial.Serial(port, 115200, timeout=0.2, write_timeout=2)


class Console:
    def __init__(self, ser: Any, timeout: float = 3.0) -> None:
        self.ser, self.timeout = ser, timeout

    def command(self, text: str, timeout: float | None = None) -> str:
        """Send one command and return its reply. Errors never include the command (it may hold a password)."""
        if "\r" in text or "\n" in text:
            raise ValueError("line breaks are not allowed")
        what = " ".join(text.split()[:2]) if text.startswith(("get ", "set ")) else text.split()[0]
        self.ser.reset_input_buffer()
        self.ser.write(text.encode("utf-8") + b"\r")
        data = b""
        end = time.monotonic() + (timeout or self.timeout)
        while time.monotonic() < end:
            data += self.ser.read(256)
            start = data.find(PREFIX)
            if start >= 0 and b"\n" in data[start + 1:]:
                reply = data[start + len(PREFIX):].split(b"\n", 1)[0].decode("utf-8", "replace").strip()
                if reply.startswith(("Error", "ERR", "(ERR", "Unknown")):
                    raise RepeaterError(f"'{what}' was refused: {reply}")
                return reply
        raise RepeaterError(f"no answer to '{what}'. Is this a MeshCore repeater, and is nothing else using the port?")

    def wake(self) -> str:
        """The first command after opening the port may be lost while the board boots."""
        self.ser.write(b"\r")
        for _ in range(4):
            try:
                return self.command("ver", timeout=1.5)
            except RepeaterError:
                pass
        return self.command("ver")

    def get(self, key: str) -> str:
        return self.command(f"get {key}").removeprefix(">").strip()

    def reboot(self) -> None:
        self.ser.write(b"reboot\r")        # no reply: the board restarts


def read(console: Console) -> dict:
    version = console.wake()
    role = console.get("role")
    if role != "repeater":
        raise RepeaterError(f"this board says it is a '{role}', not a repeater")
    radio = console.get("radio").split(",")
    if len(radio) != 4:
        raise RepeaterError("could not read the radio settings")
    return {
        "version": version, "board": console.command("board"), "public_key": console.get("public.key").lower(),
        "name": console.get("name"), "lat": float(console.get("lat")), "lon": float(console.get("lon")),
        "freq": float(radio[0]), "bw": float(radio[1]), "sf": int(radio[2]), "cr": int(radio[3]),
        "tx_power": int(console.get("tx")), "max_tx_power": MAX_TX, "bandwidths": BANDWIDTHS,
        "presets": [dict(zip(("name", "freq", "bw", "sf", "cr"), p)) for p in PRESETS],
    }


def validate(changes: dict) -> dict:
    """Check everything before anything is written. Blank fields are left alone."""
    out: dict[str, Any] = {}
    name = str(changes.get("name") or "").strip()
    if name:
        if len(name.encode()) > MAX_NAME or any(c in BAD_NAME_CHARS or ord(c) < 32 for c in name):
            raise ValueError(f"name: at most {MAX_NAME} bytes, and none of {' '.join(BAD_NAME_CHARS)}")
        out["name"] = name
    if changes.get("lat") not in (None, "") and changes.get("lon") not in (None, ""):
        lat, lon = float(changes["lat"]), float(changes["lon"])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("latitude / longitude out of range")
        out["lat"], out["lon"] = lat, lon
    if all(changes.get(k) not in (None, "") for k in ("freq", "bw", "sf", "cr")):
        freq, bw, sf, cr = float(changes["freq"]), float(changes["bw"]), int(changes["sf"]), int(changes["cr"])
        if not 150 <= freq <= 960 or bw not in BANDWIDTHS or not 5 <= sf <= 12 or not 5 <= cr <= 8:
            raise ValueError("radio settings out of range")
        out["radio"] = (freq, bw, sf, cr)
    if changes.get("tx_power") not in (None, ""):
        tx = int(changes["tx_power"])
        if not 1 <= tx <= MAX_TX:
            raise ValueError(f"TX power must be 1-{MAX_TX} dBm")
        out["tx_power"] = tx
    for key, label in (("admin_password", "admin password"), ("guest_password", "guest password")):
        value = str(changes.get(key) or "")
        if value:
            if len(value.encode()) > MAX_PASSWORD or not value.isascii() or not value.isprintable() \
                    or value != value.strip():
                raise ValueError(f"{label}: 1-{MAX_PASSWORD} plain characters, no leading or trailing spaces")
            out[key] = value
    if out.get("admin_password") and out.get("admin_password") == out.get("guest_password"):
        raise ValueError("the admin and guest passwords must differ")
    return out


def apply(console: Console, changes: dict, clock: Callable[[], float] = time.time) -> list[tuple[str, Any, Any]]:
    """Write the changed settings. Returns (field, old, new) for the change log; passwords are masked.
    Radio settings only take effect after a restart, so the repeater is rebooted when they change."""
    wanted = validate(changes)
    current = read(console)
    applied: list[tuple[str, Any, Any]] = []

    if "name" in wanted and wanted["name"] != current["name"]:
        console.command(f"set name {wanted['name']}")
        applied.append(("name", current["name"], wanted["name"]))
    for key in ("lat", "lon"):
        if key in wanted and abs(wanted[key] - current[key]) > 1e-6:
            console.command(f"set {key} {wanted[key]:.6f}")
            applied.append((key, current[key], wanted[key]))
    if "tx_power" in wanted and wanted["tx_power"] != current["tx_power"]:
        console.command(f"set tx {wanted['tx_power']}")
        applied.append(("tx_power", current["tx_power"], wanted["tx_power"]))
    # admin before guest: the firmware refuses a guest password equal to the current admin one
    if "admin_password" in wanted:
        console.command(f"password {wanted['admin_password']}")
        applied.append(("admin_password", "********", "changed"))
    if "guest_password" in wanted:
        console.command(f"set guest.password {wanted['guest_password']}")
        applied.append(("guest_password", "********", "changed"))
    if changes.get("set_clock"):
        try:
            console.command(f"time {int(clock())}")
            applied.append(("clock", None, "set"))
        except RepeaterError as e:
            if "backwards" not in str(e):     # its clock is already ahead of ours
                raise
    old_radio = (current["freq"], current["bw"], current["sf"], current["cr"])
    if "radio" in wanted and wanted["radio"] != old_radio:
        freq, bw, sf, cr = wanted["radio"]
        console.command(f"set radio {freq:g},{bw:g},{sf},{cr}")
        applied.append(("radio", list(old_radio), list(wanted["radio"])))
        console.reboot()
    return applied


class FakeRepeaterSerial:
    """A repeater console for --demo and the tests."""

    def __init__(self, state: dict | None = None) -> None:
        self.state = state if state is not None else {
            "role": "repeater", "name": "New Repeater", "lat": "0.0", "lon": "0.0", "radio": "915.000,250.000,10,5",
            "tx": "22", "password": "password", "guest.password": "", "advert.interval": "0", "rebooted": 0}
        self.out = b""

    def reset_input_buffer(self) -> None:
        self.out = b""

    def write(self, data: bytes) -> None:
        line = data.decode().rstrip("\r")
        if not line:
            return
        s = self.state
        reply = "Unknown command"
        if line == "ver":
            reply = "v1.19.0 (Build: demo)"
        elif line == "board":
            reply = "Heltec V4 (demo)"
        elif line == "advert":
            reply = "OK - Advert sent"
        elif line == "discover.neighbors":
            reply = "OK - Discover sent"
        elif line == "clock":
            reply = time.strftime("%H:%M - %d/%m/%Y UTC", time.gmtime())
        elif line == "reboot":
            s["rebooted"] += 1
            return
        elif line == "get public.key":
            reply = "> " + "ab12" * 16
        elif line.startswith("get "):
            reply = f"> {s[line[4:]]}" if line[4:] in s else "??: " + line[4:]
        elif line.startswith("password "):
            s["password"] = line[9:]
            reply = "password now: " + line[9:]
        elif line.startswith("set "):
            key, _, value = line[4:].partition(" ")
            s[key] = value
            reply = "OK - reboot to apply" if key == "radio" else "OK"
        elif line.startswith("time "):
            reply = "OK - clock set"
        self.out += data + b"\n  -> " + reply.encode() + b"\r\n"

    def read(self, n: int) -> bytes:
        out, self.out = self.out[:n], self.out[n:]
        if not out:
            time.sleep(0.005)
        return out

    def close(self) -> None:
        pass
