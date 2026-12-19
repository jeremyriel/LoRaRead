"""Read and change a MeshCore companion radio's own settings over USB.

Nothing here runs by itself: every write comes from a click in manual mode, and returns (field, old, new)
for the change log. The radio region is the user's legal choice - presets are only offered."""
from __future__ import annotations

from typing import Any

from .radio import MeshCoreError, MeshCoreRadio, check

# name, frequency MHz, bandwidth kHz, spreading factor, coding rate (4/x)
# From MeshCore's community presets (https://api.meshcore.nz/api/v1/config), December 2026.
PRESETS = [
    ("USA", 910.525, 62.5, 7, 5), ("USA - Southern California", 927.875, 62.5, 7, 5),
    ("Canada", 910.525, 62.5, 7, 5), ("EU/UK (Narrow)", 869.618, 62.5, 8, 8),
    ("Australia", 915.8, 250, 10, 5), ("Australia (Narrow)", 916.575, 62.5, 7, 7),
    ("New Zealand (Narrow)", 917.375, 62.5, 7, 5), ("Switzerland", 869.618, 62.5, 8, 8),
]
BANDWIDTHS = (7.8, 10.4, 15.6, 20.8, 31.25, 41.7, 62.5, 125, 250, 500)
TELEMETRY_MODES = {0: "deny", 1: "per contact", 2: "allow all"}


def summary(radio: MeshCoreRadio) -> dict:
    client = radio.iface
    me = client.mc.self_info or {}
    return {
        "name": me.get("name"), "lat": me.get("adv_lat"), "lon": me.get("adv_lon"),
        "share_position": bool(me.get("adv_loc_policy")),
        "freq": me.get("radio_freq"), "bw": me.get("radio_bw"), "sf": me.get("radio_sf"), "cr": me.get("radio_cr"),
        "tx_power": me.get("tx_power"), "max_tx_power": me.get("max_tx_power"),
        "telemetry_base": me.get("telemetry_mode_base"), "telemetry_location": me.get("telemetry_mode_loc"),
        "telemetry_environment": me.get("telemetry_mode_env"), "telemetry_modes": TELEMETRY_MODES,
        "bandwidths": BANDWIDTHS,
        "presets": [dict(zip(("name", "freq", "bw", "sf", "cr"), p)) for p in PRESETS],
        "channels": [{"index": c["index"], "name": c["name"]} for c in radio.channels],
        "max_channels": radio.info.get("max_channels"),
    }


def _refresh(radio: MeshCoreRadio, mc: Any) -> None:
    check(radio._run(mc.commands.send_appstart()), "re-reading the radio")


def apply(radio: MeshCoreRadio, changes: dict) -> list[tuple[str, Any, Any]]:
    """Change name / position / radio parameters / TX power / telemetry permissions."""
    mc = radio.iface.mc
    me = dict(mc.self_info or {})
    applied: list[tuple[str, Any, Any]] = []
    run = radio._run

    name = (changes.get("name") or "").strip()
    if name and name != me.get("name"):
        if len(name.encode()) > 31:
            raise ValueError("name is longer than 31 bytes")
        check(run(mc.commands.set_name(name)), "setting the name")
        applied.append(("name", me.get("name"), name))

    if "lat" in changes and "lon" in changes:
        lat, lon = float(changes["lat"]), float(changes["lon"])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("latitude / longitude out of range")
        check(run(mc.commands.set_coords(lat, lon)), "setting the position")
        applied.append(("position", [me.get("adv_lat"), me.get("adv_lon")], [lat, lon]))

    if "share_position" in changes and bool(changes["share_position"]) != bool(me.get("adv_loc_policy")):
        check(run(mc.commands.set_advert_loc_policy(1 if changes["share_position"] else 0)), "position sharing")
        applied.append(("share_position", bool(me.get("adv_loc_policy")), bool(changes["share_position"])))

    if any(k in changes for k in ("freq", "bw", "sf", "cr")):
        old = [me.get("radio_freq"), me.get("radio_bw"), me.get("radio_sf"), me.get("radio_cr")]
        new = [float(changes.get("freq", old[0])), float(changes.get("bw", old[1])),
               int(changes.get("sf", old[2])), int(changes.get("cr", old[3]))]
        if not 150 <= new[0] <= 960:
            raise ValueError("frequency out of range")
        if new[1] not in BANDWIDTHS or not 5 <= new[2] <= 12 or not 5 <= new[3] <= 8:
            raise ValueError("bandwidth, spreading factor or coding rate out of range")
        if new != old:
            check(run(mc.commands.set_radio(*new)), "setting the radio parameters")
            applied.append(("radio", old, new))

    if "tx_power" in changes and int(changes["tx_power"]) != me.get("tx_power"):
        power = int(changes["tx_power"])
        if not 1 <= power <= int(me.get("max_tx_power") or 22):
            raise ValueError(f"TX power must be 1-{me.get('max_tx_power') or 22} dBm")
        check(run(mc.commands.set_tx_power(power)), "setting TX power")
        applied.append(("tx_power", me.get("tx_power"), power))

    for key, setter in (("telemetry_base", "set_telemetry_mode_base"), ("telemetry_location", "set_telemetry_mode_loc"),
                        ("telemetry_environment", "set_telemetry_mode_env")):
        field = {"telemetry_base": "telemetry_mode_base", "telemetry_location": "telemetry_mode_loc",
                 "telemetry_environment": "telemetry_mode_env"}[key]
        if key in changes and int(changes[key]) != me.get(field):
            mode = int(changes[key])
            if mode not in TELEMETRY_MODES:
                raise ValueError(f"{key} must be 0, 1 or 2")
            check(run(getattr(mc.commands, setter)(mode)), f"setting {key}")
            applied.append((key, me.get(field), mode))
            _refresh(radio, mc)     # the three modes share one byte: re-read before the next one
            me = dict(mc.self_info or {})

    if applied:
        _refresh(radio, mc)
    return applied


def set_channel(radio: MeshCoreRadio, index: int, name: str, secret_hex: str | None) -> None:
    mc = radio.iface.mc
    name = (name or "").strip()
    if not 0 <= index < int(radio.info.get("max_channels") or 8):
        raise ValueError("no such channel slot")
    secret = bytes.fromhex(secret_hex) if secret_hex else None
    if secret is not None and len(secret) != 16:
        raise ValueError("a channel key is 32 hex characters")
    if name and secret is None and not name.startswith("#"):
        raise ValueError("enter the channel key, or use a public #hashtag name")
    check(radio._run(mc.commands.set_channel(index, name, secret if name else bytes(16))), "setting the channel")
    radio._run(radio.refresh_channels(mc), timeout=60)


def advert(radio: MeshCoreRadio, flood: bool) -> None:
    check(radio._run(radio.iface.mc.commands.send_advert(flood=flood)), "advert")


def reboot(radio: MeshCoreRadio) -> None:
    client = radio.iface
    if client is None:
        raise MeshCoreError("radio not connected")
    radio._spawn(client.mc.commands.reboot())     # the radio sends no reply; the watchdog reconnects
    radio._lost.set()
