"""Read/write the radio's own configuration over USB, driven by the protobuf descriptors.

That exposes every scalar setting the firmware offers (LoRa region/preset/hop limit/TX power, device role,
position & telemetry intervals, modules...) without hard-coding them.
"""
from __future__ import annotations

import base64
import logging
from typing import Any

from google.protobuf.descriptor import FieldDescriptor as FD

log = logging.getLogger(__name__)

LOCAL_SECTIONS = ["device", "lora", "position", "power", "display", "network", "bluetooth"]
MODULE_SECTIONS = ["telemetry", "neighbor_info", "mqtt", "store_forward", "range_test", "serial",
                   "external_notification", "canned_message", "detection_sensor", "paxcounter",
                   "ambient_lighting", "remote_hardware", "audio", "traffic_management"]
SECRET_FIELDS = {("network", "wifi_psk"), ("mqtt", "password")}

INT_TYPES = {FD.TYPE_INT32, FD.TYPE_UINT32, FD.TYPE_INT64, FD.TYPE_UINT64, FD.TYPE_SINT32, FD.TYPE_SINT64,
             FD.TYPE_FIXED32, FD.TYPE_FIXED64, FD.TYPE_SFIXED32, FD.TYPE_SFIXED64}
FLOAT_TYPES = {FD.TYPE_FLOAT, FD.TYPE_DOUBLE}


def _is_repeated(f) -> bool:
    rep = getattr(f, "is_repeated", None)
    if rep is not None:
        return bool(rep() if callable(rep) else rep)
    return f.label == FD.LABEL_REPEATED


def _kind(f) -> str:
    if _is_repeated(f):
        return "repeated"
    if f.type == FD.TYPE_BOOL:
        return "bool"
    if f.type == FD.TYPE_ENUM:
        return "enum"
    if f.type in INT_TYPES:
        return "int"
    if f.type in FLOAT_TYPES:
        return "float"
    if f.type == FD.TYPE_STRING:
        return "string"
    if f.type == FD.TYPE_BYTES:
        return "bytes"
    return "message"


def _section_msg(node, scope: str, section: str):
    root = node.localConfig if scope == "local" else node.moduleConfig
    allowed = LOCAL_SECTIONS if scope == "local" else MODULE_SECTIONS
    if section not in allowed:
        raise ValueError(f"unknown/unsupported {scope} section {section!r}")
    return getattr(root, section)


def describe(iface) -> dict:
    node = iface.localNode
    out: dict[str, Any] = {"local": {}, "module": {}}
    for scope, sections in (("local", LOCAL_SECTIONS), ("module", MODULE_SECTIONS)):
        root = node.localConfig if scope == "local" else node.moduleConfig
        for sec in sections:
            if sec not in root.DESCRIPTOR.fields_by_name:
                continue
            msg = getattr(root, sec)
            fields = []
            for f in msg.DESCRIPTOR.fields:
                kind = _kind(f)
                val = getattr(msg, f.name)
                entry: dict[str, Any] = {"name": f.name, "kind": kind}
                if kind == "enum":
                    entry["options"] = [v.name for v in f.enum_type.values]
                    entry["value"] = f.enum_type.values_by_number.get(val).name if val in f.enum_type.values_by_number else val
                elif kind in ("bool", "int", "float", "string"):
                    entry["value"] = val
                else:
                    entry["value"] = None
                    entry["readonly"] = True
                if (sec, f.name) in BLOCKED:
                    entry["readonly"] = True  # could lock out a button-less radio
                if (sec, f.name) in SECRET_FIELDS:
                    entry["secret"] = True
                    entry["value"] = "" if not val else "********"
                fields.append(entry)
            out[scope][sec] = fields
    return out


def coerce(f, value: Any) -> Any:
    kind = _kind(f)
    if kind == "bool":
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    if kind == "int":
        return int(value)
    if kind == "float":
        return float(value)
    if kind == "string":
        return str(value)
    if kind == "enum":
        if isinstance(value, str) and not value.lstrip("-").isdigit():
            ev = f.enum_type.values_by_name.get(value)
            if ev is None:
                raise ValueError(f"{value!r} is not a valid option for {f.name}")
            return ev.number
        return int(value)
    raise ValueError(f"field {f.name} ({kind}) cannot be edited here")


def set_fields(iface, scope: str, section: str, changes: dict[str, Any]) -> list[tuple[str, Any, Any]]:
    """Apply several field changes to one section and write it to the radio. Returns (field, old, new)."""
    node = iface.localNode
    msg = _section_msg(node, scope, section)
    applied = []
    for name, value in changes.items():
        f = msg.DESCRIPTOR.fields_by_name.get(name)
        if f is None:
            raise ValueError(f"unknown field {section}.{name}")
        if (section, name) in SECRET_FIELDS and value in ("", "********", None):
            continue
        new = coerce(f, value)
        check_blocked(section, name, new)
        old = getattr(msg, name)
        if old != new:
            setattr(msg, name, new)
            applied.append((name, old, new))
    if applied:
        node.beginSettingsTransaction()
        try:
            node.writeConfig(section)
        finally:
            node.commitSettingsTransaction()
    return applied


def set_owner(iface, long_name: str | None, short_name: str | None) -> None:
    if short_name and len(short_name) > 4:
        raise ValueError("short name max 4 characters")
    iface.localNode.setOwner(long_name=long_name or None, short_name=short_name or None)


def set_fixed_position(iface, lat: float, lon: float, alt: int = 0) -> None:
    iface.localNode.setFixedPosition(float(lat), float(lon), int(alt or 0))


def remove_fixed_position(iface) -> None:
    iface.localNode.removeFixedPosition()


def channels(iface) -> list[dict]:
    from meshtastic.protobuf import channel_pb2

    out = []
    for ch in iface.localNode.channels or []:
        role = channel_pb2.Channel.Role.Name(ch.role)
        if role == "DISABLED":
            continue
        psk = bytes(ch.settings.psk)
        if psk == b"\x01":
            psk_desc = "default (AQ==)"
        elif not psk:
            psk_desc = "none (unencrypted)"
        else:
            psk_desc = f"custom {len(psk) * 8}-bit"
        name = ch.settings.name or ("LongFast (default)" if ch.index == 0 else f"Channel {ch.index}")
        out.append({"index": ch.index, "role": role, "name": name, "psk": psk_desc,
                    "uplink": ch.settings.uplink_enabled, "downlink": ch.settings.downlink_enabled})
    return out


def channel_url(iface) -> str:
    return iface.localNode.getURL(includeAll=True)


def set_channel_url(iface, url: str, add_only: bool = False) -> None:
    iface.localNode.setURL(url, addOnly=add_only)


def reboot(iface, secs: int = 5) -> None:
    iface.localNode.reboot(secs)


# ---------------------------------------------------------------------------
# Quick setup: the handful of settings a button-less Heltec V3 needs, written in ONE settings transaction
# (so the radio reboots at most once).
# ---------------------------------------------------------------------------
SETUP_FIELDS: list[tuple[str, str, str, str, str]] = [
    # key, scope, section, field, help
    ("region", "local", "lora", "region", "Required. Until a region is set the radio will not transmit or receive."),
    ("modem_preset", "local", "lora", "modem_preset", "Must match your mesh. LONG_FAST is the default public mesh."),
    ("hop_limit", "local", "lora", "hop_limit", "How many times your messages may be relayed (1-7, default 3)."),
    ("tx_power", "local", "lora", "tx_power", "dBm. 0 = maximum legal power for the region."),
    ("tx_enabled", "local", "lora", "tx_enabled", "Turn off to make the node receive-only."),
    ("role", "local", "device", "role", "CLIENT is right for a base station. Don't pick ROUTER/REPEATER unless the node has a great location."),
    ("node_info_broadcast_secs", "local", "device", "node_info_broadcast_secs", "How often it announces its name (seconds, default 10800)."),
    ("tzdef", "local", "device", "tzdef", "POSIX timezone for the OLED clock, e.g. EST5EDT,M3.2.0,M11.1.0 or MST7MDT,M3.2.0,M11.1.0"),
    ("position_broadcast_secs", "local", "position", "position_broadcast_secs", "How often it broadcasts its (fixed) position."),
    ("neighbor_enabled", "module", "neighbor_info", "enabled", "Share which nodes it hears directly - improves the network graph."),
    ("neighbor_lora", "module", "neighbor_info", "transmit_over_lora", "Also send neighbor info over LoRa (firmware ignores this on the default public channel)."),
    ("neighbor_interval", "module", "neighbor_info", "update_interval", "Seconds between neighbor reports (firmware minimum 14400)."),
    ("device_telemetry", "module", "telemetry", "device_telemetry_enabled", "Broadcast battery/voltage/channel-utilisation to the mesh."),
    ("device_interval", "module", "telemetry", "device_update_interval", "Seconds between device telemetry broadcasts (e.g. 1800)."),
    ("screen_on_secs", "local", "display", "screen_on_secs", "How long the OLED stays on after activity (seconds)."),
    ("bluetooth", "local", "bluetooth", "enabled", "Turn off if you only manage the node over USB (saves power; phone app can't pair)."),
]

# Settings that could lock you out of a button-less radio over USB - refused.
BLOCKED = {("device", "is_managed"): True, ("device", "serial_enabled"): False}


def _field_info(msg, name: str) -> dict:
    f = msg.DESCRIPTOR.fields_by_name[name]
    kind = _kind(f)
    val = getattr(msg, name)
    info: dict[str, Any] = {"kind": kind, "value": val}
    if kind == "enum":
        info["options"] = [v.name for v in f.enum_type.values]
        ev = f.enum_type.values_by_number.get(val)
        info["value"] = ev.name if ev else val
    return info


def setup_summary(iface) -> dict:
    node = iface.localNode
    user = iface.getMyUser() or {}
    fields = []
    for key, scope, section, name, help_ in SETUP_FIELDS:
        try:
            msg = _section_msg(node, scope, section)
            if name not in msg.DESCRIPTOR.fields_by_name:
                continue
            fields.append({"key": key, "scope": scope, "section": section, "field": name, "help": help_,
                           **_field_info(msg, name)})
        except ValueError:
            continue
    region = node.localConfig.lora.region
    pos = node.localConfig.position
    return {
        "long_name": user.get("longName"), "short_name": user.get("shortName"),
        "needs_region": region == 0,
        "fixed_position": bool(getattr(pos, "fixed_position", False)),
        "fields": fields,
    }


def check_blocked(section: str, field: str, value: Any) -> None:
    bad = BLOCKED.get((section, field))
    if bad is not None and bool(value) == bad:
        raise ValueError(f"{section}.{field}={value} is blocked: it could lock you out of a radio that has no buttons.")


def apply_setup(iface, changes: dict[str, Any], long_name: str | None = None,
                short_name: str | None = None) -> list[tuple[str, Any, Any]]:
    """Apply quick-setup changes in one settings transaction. Returns (section.field, old, new) for each change."""
    node = iface.localNode
    spec = {k: (scope, section, name) for k, scope, section, name, _ in SETUP_FIELDS}
    dirty: dict[tuple[str, str], None] = {}
    applied: list[tuple[str, Any, Any]] = []
    for key, value in changes.items():
        if key not in spec:
            raise ValueError(f"unknown setup field {key!r}")
        scope, section, name = spec[key]
        msg = _section_msg(node, scope, section)
        f = msg.DESCRIPTOR.fields_by_name[name]
        new = coerce(f, value)
        if name == "hop_limit" and not 1 <= new <= 7:
            raise ValueError("hop_limit must be 1-7")
        old = getattr(msg, name)
        if old != new:
            setattr(msg, name, new)
            dirty[(scope, section)] = None
            applied.append((f"{section}.{name}", old, new))

    user = iface.getMyUser() or {}
    owner_change = {}
    if long_name and long_name.strip() and long_name.strip() != user.get("longName"):
        owner_change["long_name"] = long_name.strip()[:39]
    if short_name and short_name.strip() and short_name.strip() != user.get("shortName"):
        if len(short_name.strip()) > 4:
            raise ValueError("short name max 4 characters")
        owner_change["short_name"] = short_name.strip()
    if not dirty and not owner_change:
        return []

    node.beginSettingsTransaction()
    try:
        if owner_change:
            node.setOwner(**owner_change)
            applied += [(f"owner.{k}", user.get("longName" if k == "long_name" else "shortName"), v)
                        for k, v in owner_change.items()]
        for _scope, section in dirty:
            node.writeConfig(section)
    finally:
        node.commitSettingsTransaction()
    return applied


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()
