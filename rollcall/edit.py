"""Changes the inventory file from the page, touching only the text that has to change.

The file is also edited by hand, so its comments and layout must survive. PyYAML can say where
each value sits in the text, so a change replaces just that stretch. The result is then loaded
again and has to equal the old contents plus the requested change. If it does not, because the
file uses some layout this code does not handle, nothing is saved.

Only the fields below can be set. Checks and `via` cannot: they decide which commands run and
where, and the page must never be a way to run commands.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import yaml

from .config import ConfigError, Device, Inventory, StrictLoader, parse
from .monitor import Monitor

log = logging.getLogger("rollcall")

FIELDS = ("type", "host", "parent", "maintenance", "url", "notes")
KEEP_BACKUPS = 50
# A `command` check may hand the host to a shell, so nothing with a meaning there gets in.
_SAFE_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9.:_-]*")


class EditError(Exception):
    """The change was refused. The message is shown on the page."""


class Conflict(EditError):
    """The file is not the one the change was based on."""


# --- Changing the text --------------------------------------------------------


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(str, lambda dumper, text: dumper.represent_scalar(
    "tag:yaml.org,2002:str", text, style='"' if "\n" in text else None))


def _dump(value: Any) -> str:
    """One line of YAML that is valid inside {} as well as outside."""
    return yaml.dump([value], Dumper=_Dumper, default_flow_style=True, allow_unicode=True,
                     sort_keys=False, width=float("inf")).strip()[1:-1]


def _pair(key: str, value: Any) -> str:
    return _dump({key: value})[1:-1]


def _end(text: str, node: yaml.Node) -> int:
    """Where a node's own text stops. PyYAML's marks can include the blank lines after it."""
    if isinstance(node, yaml.CollectionNode) and not node.flow_style:
        last = node.value[-1]
        return _end(text, last[1] if isinstance(last, tuple) else last)
    if isinstance(node, yaml.ScalarNode) and node.style in ("|", ">"):
        return len(text[:node.end_mark.index].rstrip())
    return node.end_mark.index


def _line_end(text: str, at: int) -> int:
    found = text.find("\n", at)
    return len(text) if found < 0 else found


def _find(text: str, path: tuple[str, ...]):
    """The deepest mapping on the path, the position in it, and the keys that do not exist yet."""
    mapping, index, node = None, None, yaml.compose(text, yaml.SafeLoader)
    for depth, key in enumerate(path):
        if not isinstance(node, yaml.MappingNode):
            return mapping, index, path[depth:]
        mapping = node
        index = next((i for i, (k, _) in enumerate(node.value) if k.value == key), None)
        if index is None:
            return mapping, None, path[depth:]
        node = node.value[index][1]
    return mapping, index, ()


def _set(text: str, path: tuple[str, ...], value: Any) -> str:
    mapping, index, missing = _find(text, path)
    if mapping is None:
        raise EditError("The inventory file is empty.")
    if index is None:
        key, *missing = missing
    for name in reversed(missing):
        value = {name: value}
    if index is not None:
        node = mapping.value[index][1]
        start = node.start_mark.index
        space = " " if text[start - 1] == ":" else ""
        return text[:start] + space + _dump(value) + text[_end(text, node):]
    if mapping.flow_style:
        if not mapping.value:
            at = mapping.start_mark.index + 1
            return text[:at] + _pair(key, value) + text[at:]
        at = _end(text, mapping.value[-1][1])
        return f"{text[:at]}, {_pair(key, value)}{text[at:]}"
    at = _line_end(text, _end(text, mapping.value[-1][1]))
    indent = " " * mapping.value[0][0].start_mark.column
    return f"{text[:at]}\n{indent}{_pair(key, value)}{text[at:]}"


def _remove(text: str, path: tuple[str, ...]) -> str:
    mapping, index, _ = _find(text, path)
    items = mapping.value
    start, end = items[index][0].start_mark.index, _end(text, items[index][1])
    if not mapping.flow_style:
        start = text.rfind("\n", 0, start) + 1
        end = _line_end(text, end) + 1
    elif index + 1 < len(items):
        end = items[index + 1][0].start_mark.index
    elif index:
        start = _end(text, items[index - 1][1])
    return text[:start] + text[end:]


def _rename(text: str, path: tuple[str, ...], new: str) -> str:
    mapping, index, _ = _find(text, path)
    key = mapping.value[index][0]
    return text[:key.start_mark.index] + _dump(new) + text[key.end_mark.index:]


def _plain(value: Any) -> Any:
    """Contents in a form that can be compared: text keys, and an empty mapping is the same as none."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()} or None
    return [_plain(v) for v in value] if isinstance(value, list) else value


class Draft:
    """The file's text and its contents, changed side by side."""

    def __init__(self, text: str):
        self.text = text
        self.data = self._contents() or {}

    def _contents(self) -> Any:
        return _plain(yaml.load(self.text, StrictLoader))

    def get(self, *path: str) -> dict[str, Any]:
        node = self.data
        for key in path:
            node = node.get(key) or {}
        return node

    def set(self, path: tuple[str, ...], value: Any) -> None:
        self.text = _set(self.text, path, value)
        node = self.data
        for key in path[:-1]:
            if node.get(key) is None:
                node[key] = {}
            node = node[key]
        node[path[-1]] = value

    def remove(self, path: tuple[str, ...]) -> None:
        self.text = _remove(self.text, path)
        del self.get(*path[:-1])[path[-1]]

    def rename(self, path: tuple[str, ...], new: str) -> None:
        self.text = _rename(self.text, path, new)
        node = self.get(*path[:-1])
        node[new] = node.pop(path[-1])

    def finish(self) -> Inventory:
        """The new inventory, once it is known to be valid and to hold exactly the change."""
        try:
            inventory = parse(self.text)
            same = self._contents() == _plain(self.data)
        except yaml.YAMLError:
            same = False
        if not same:
            raise EditError("This part of the file is laid out in a way the page cannot change "
                            "safely. Nothing was saved. Please edit the file by hand.")
        return inventory


# --- The edits the page offers ------------------------------------------------


def _shown(value: Any) -> str:
    """A stored value as the form shows it. Sent back unchanged, it leaves the file alone."""
    if value in (None, False):
        return ""
    return "in maintenance" if value is True else str(value)


def _texts(value: Any, what: str) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
        raise EditError(f"{what}: expected text values")
    return value


def _apply(draft: Draft, path: tuple[str, ...], wanted: dict[str, str]) -> None:
    current = draft.get(*path)
    for key in [*wanted, *(k for k in current if k not in wanted)]:
        new, old = wanted.get(key, ""), current.get(key)
        if new == _shown(old):
            continue
        if new.strip():
            draft.set((*path, key), new.strip())
        else:
            draft.remove((*path, key))


def _layers(draft: Draft):
    yield ("defaults",)
    for name in draft.get("types"):
        yield "types", name
    for group in draft.get("groups"):
        yield "groups", group
        for name in draft.get("groups", group, "devices"):
            yield "groups", group, "devices", name


def change(text: str, group: str, name: str | None, device: dict[str, Any] | None) -> str:
    """Add a device (no name), change one, or remove one (no device). Returns the new text."""
    before = parse(text).devices
    draft = Draft(text)
    if group not in draft.get("groups"):
        raise EditError(f"There is no group {group!r}.")
    members = ("groups", group, "devices")
    if name is not None and name not in draft.get(*members):
        raise EditError(f"There is no device {name!r} in {group!r}.")

    if device is None:
        if name is None:
            raise EditError("Nothing to change.")
        draft.remove((*members, name))
    else:
        fields = dict(device)
        info = {k.strip(): v for k, v in _texts(fields.pop("info", {}), "info").items()}
        new_name = _texts(fields, "device").pop("name", "").strip()
        unknown = set(fields) - set(FIELDS)
        if unknown:
            raise EditError(f"The page cannot set {', '.join(sorted(unknown))}.")
        if not new_name or not new_name.isprintable():
            raise EditError("Give the device a name.")
        if any(not key or not key.isprintable() for key in info):
            raise EditError("Every fact needs a name.")
        if new_name != name and new_name in before:
            raise EditError(f"There already is a device {new_name!r}.")
        if name is None:
            draft.set((*members, new_name), {
                **{k: fields[k].strip() for k in FIELDS if fields.get(k, "").strip()},
                **({"info": facts} if (facts := {k: v.strip() for k, v in info.items()
                                                 if v.strip()}) else {})})
        else:
            path = (*members, name)
            own = draft.get(*path)
            # Leave out what the form does not know about, so that it is not taken as removed.
            _apply(draft, path, {**{k: _shown(v) for k, v in own.items()}, **fields})
            _apply(draft, (*path, "info"), info)
            if new_name != name:
                for layer in list(_layers(draft)):
                    if draft.get(*layer).get("parent") == name:
                        draft.set((*layer, "parent"), new_name)
                draft.rename(path, new_name)

    for changed in draft.finish().devices.values():
        if changed != before.get(changed.name) and not _SAFE_HOST.fullmatch(changed.host):
            raise EditError(f"{changed.name}: the host can only have letters, digits and . : _ -")
    return draft.text


class Editor:
    """Reads and saves the file the monitor watches."""

    def __init__(self, monitor: Monitor, backups: Path):
        self.monitor = monitor
        self.path = Path(monitor.path)
        self.backups = backups

    def _read(self) -> tuple[str, str]:
        data = self.path.read_bytes()
        return data.decode(), hashlib.sha256(data).hexdigest()

    def form(self) -> dict[str, Any]:
        """What the page needs to show the form. Only what it can edit, so no checks."""
        with self.monitor.file_lock:
            text, version = self._read()
        try:
            devices: dict[str, Device] = parse(text).devices
        except ConfigError:
            raise Conflict("The inventory file has an error. Fix it by hand first; "
                           "`sudo rollcall validate` says where.") from None
        draft = Draft(text)
        own = {name: draft.get("groups", d.group, "devices", name) for name, d in devices.items()}
        return {
            "version": version,
            "groups": list(draft.get("groups")),
            "types": list(draft.get("types")),
            "devices": {name: {**{f: _shown(own[name].get(f)) for f in FIELDS},
                               "info": {k: _shown(v) for k, v in (own[name].get("info") or {}).items()}}
                        for name in devices},
        }

    def save(self, request: Any) -> None:
        if not isinstance(request, dict) or not isinstance(request.get("group"), str) \
                or not isinstance(request.get("name"), (str, type(None))) \
                or not isinstance(request.get("device"), (dict, type(None))):
            raise EditError("The request is not one this page sends.")
        name, device = request.get("name"), request.get("device")
        with self.monitor.file_lock:
            text, version = self._read()
            if request.get("version") != version:
                raise Conflict("The inventory was changed somewhere else in the meantime. "
                               "Close this form, open it again and repeat your change.")
            try:
                new = change(text, request["group"], name, device)
            except ConfigError as exc:
                raise EditError(str(exc)) from None
            if new != text:
                self._back_up(text, version)
                self._write(new)
        log.info("inventory changed on the page: %r", name or device.get("name"))
        self.monitor.hurry.set()

    def _back_up(self, text: str, version: str) -> None:
        self.backups.mkdir(mode=0o700, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        target = self.backups / f"inventory-{stamp}-{time.time_ns() % 10**9:09}-{version[:8]}.yaml"
        with open(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(text.encode())
            out.flush()
            os.fsync(out.fileno())
        for old in sorted(self.backups.glob("inventory-*.yaml"))[:-KEEP_BACKUPS]:
            old.unlink()

    def _write(self, text: str) -> None:
        # In place, so that the service needs no write access to the folder around the file.
        with open(self.path, "r+b") as out:
            out.write(text.encode())
            out.truncate()
            out.flush()
            os.fsync(out.fileno())
