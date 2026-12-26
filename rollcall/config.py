"""Loads and validates the inventory.

Each device is built from four layers, later ones winning:

    defaults  ->  types.<type>  ->  groups.<group>  ->  the device itself

`info` maps are merged and `extra_checks` lists are appended across layers.
Everything else is replaced.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import checks


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Device:
    name: str
    group: str
    type: str
    host: str
    checks: tuple[checks.Check, ...] = ()
    parent: str | None = None
    via: str | None = None
    timeout: int = 2
    maintenance: str | None = None
    url: str | None = None
    notes: str | None = None
    info: dict[str, Any] = field(default_factory=dict)
    required_info: tuple[str, ...] = ()

    @property
    def missing_info(self) -> list[str]:
        return [key for key in self.required_info if self.info.get(key) in (None, "")]


@dataclass(frozen=True)
class Inventory:
    devices: dict[str, Device]
    interval: int = 60
    workers: int = 32


# What a layer may contain. This is the only place a new device field is declared
# besides the Device class.
LAYER_FIELDS: dict[str, tuple[type, ...]] = {
    "type": (str,),
    "host": (str,),
    "checks": (list,),
    "extra_checks": (list,),
    "parent": (str,),
    "via": (str,),
    "timeout": (int,),
    "maintenance": (str, bool),
    "url": (str,),
    "notes": (str,),
    "info": (dict,),
    "required_info": (list,),
}
SETTINGS: dict[str, tuple[type, ...]] = {"interval": (int,), "workers": (int,)}
# The page shows the inventory to anyone who can open it, so credentials do not belong in it.
_SECRET_WORD = r"(?:passw(?:or)?d|passphrase|secret|token|api[ _-]?key|private[ _-]?key|credentials?)"
_SECRET_KEY = re.compile(rf"(?:^|[ _-]){_SECRET_WORD}s?$", re.IGNORECASE)
_SECRET_TEXT = re.compile(
    rf"{_SECRET_WORD}\s*[:=]\s*\S|--{_SECRET_WORD}\s+\S|://[^/\s:@]+:[^/\s@]+@"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY|\bauthorization:\s*\S", re.IGNORECASE)
MAX_INTERVAL = 299  # seconds; checks always start less than 5 minutes apart


class StrictLoader(yaml.SafeLoader):
    """PyYAML silently keeps the last of two identical keys. Refuse them instead."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key, _ in node.value:
            if str(key.value) in seen:
                raise ConfigError(f"line {key.start_mark.line + 1}: {key.value!r} appears twice")
            seen.add(str(key.value))
        return super().construct_mapping(node, deep)


def _refuse_secrets(value: Any, where: str = "inventory") -> None:
    """Names the place, never the value: the message ends up in logs."""
    if isinstance(value, dict):
        for key, item in value.items():
            if item not in (None, "") and _SECRET_KEY.search(str(key)):
                raise ConfigError(f"{where}: {key!r} looks like a secret; keep it out of the inventory")
            _refuse_secrets(item, f"{where} > {key}")
    elif isinstance(value, list):
        for item in value:
            _refuse_secrets(item, where)
    elif isinstance(value, str) and _SECRET_TEXT.search(value):
        raise ConfigError(f"{where}: this looks like it contains a secret; keep it out of the inventory")


def load(path: str | Path) -> Inventory:
    try:
        return parse(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(str(exc)) from None


def parse(text: str) -> Inventory:
    try:
        raw = yaml.load(text, StrictLoader)
    except yaml.YAMLError as exc:
        raise ConfigError(str(exc)) from None

    _refuse_secrets(raw)
    sections = {name: (dict,) for name in ("settings", "defaults", "types", "groups")}
    raw = _validate("inventory", raw, sections)
    settings = _validate("settings", raw.get("settings"), SETTINGS)
    for key, value in settings.items():
        if value is None or value < 1:
            raise ConfigError(f"settings: {key} must be at least 1")
    if settings.get("interval", 1) > MAX_INTERVAL:
        raise ConfigError(f"settings: interval must be at most {MAX_INTERVAL} (under 5 minutes)")
    defaults = _validate("defaults", raw.get("defaults"), LAYER_FIELDS)
    types = {
        str(name): _validate(f"type {name}", layer, LAYER_FIELDS)
        for name, layer in (raw.get("types") or {}).items()
    }

    devices: dict[str, Device] = {}
    for group, body in (raw.get("groups") or {}).items():
        shared = _validate(f"group {group}", body, {**LAYER_FIELDS, "devices": (dict,)})
        members = shared.pop("devices", None) or {}
        for name, own in members.items():
            name = str(name)
            if name in devices:
                raise ConfigError(f"device {name}: also defined in group {devices[name].group}")
            own = _validate(f"device {name}", own, LAYER_FIELDS)
            devices[name] = _build(name, str(group), defaults, types, shared, own)

    _check_parents(devices)
    return Inventory(devices, **settings)


def _validate(where: str, layer: Any, allowed: dict[str, tuple[type, ...]]) -> dict[str, Any]:
    if layer is None:
        return {}
    if not isinstance(layer, dict):
        raise ConfigError(f"{where}: expected `key: value` pairs")
    for key, value in layer.items():
        if key not in allowed:
            raise ConfigError(f"{where}: unknown key {key!r} (allowed: {', '.join(allowed)})")
        wrong_bool = isinstance(value, bool) and bool not in allowed[key]
        if value is not None and (wrong_bool or not isinstance(value, allowed[key])):
            wanted = " or ".join(t.__name__ for t in allowed[key])
            raise ConfigError(f"{where}: {key} must be a {wanted}, not {value!r}")
    return dict(layer)


def _build(name, group, defaults, types, shared, own) -> Device:
    kind = own.get("type") or shared.get("type") or defaults.get("type")
    if kind not in types:
        raise ConfigError(f"device {name}: type {kind!r} is not defined under `types`")

    merged: dict[str, Any] = {"host": name, "info": {}, "extra_checks": [], "checks": []}
    for layer in (defaults, types[kind], shared, own):
        for key, value in layer.items():
            if key == "info":
                merged[key] = {**merged[key], **(value or {})}
            elif key == "extra_checks":
                merged[key] = merged[key] + (value or [])
            else:
                merged[key] = value
    merged["type"] = kind

    try:
        specs = (merged.pop("checks") or []) + merged.pop("extra_checks")
        merged["checks"] = tuple(checks.parse(spec) for spec in specs)
    except ValueError as exc:
        raise ConfigError(f"device {name}: {exc}") from None

    merged["required_info"] = tuple(merged.get("required_info") or ())
    if merged.get("maintenance") is True:
        merged["maintenance"] = "in maintenance"
    # A group-wide parent is usually itself in the group.
    if merged.get("parent") == name:
        merged["parent"] = None
    for key in ("host", "via"):
        if (merged.get(key) or "").startswith("-"):
            raise ConfigError(f"device {name}: {key} cannot start with '-'")
    if merged.get("url") and not merged["url"].startswith(("http://", "https://")):
        raise ConfigError(f"device {name}: url must start with http:// or https://")
    if (merged.get("timeout") or 1) < 1:
        raise ConfigError(f"device {name}: timeout must be at least 1")

    return Device(name=name, group=group, **{k: v for k, v in merged.items()
                                             if v not in (None, False)})


def _check_parents(devices: dict[str, Device]) -> None:
    for device in devices.values():
        path, parent = [device.name], device.parent
        while parent:
            if parent not in devices:
                raise ConfigError(f"device {path[-1]}: parent {parent!r} is not in the inventory")
            if parent in path:
                raise ConfigError(f"parent loop: {' -> '.join([*path, parent])}")
            path.append(parent)
            parent = devices[parent].parent
