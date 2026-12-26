"""Runs the checks on a schedule and turns the results into one status per device."""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .config import ConfigError, Device, Inventory, load
from .store import Store

log = logging.getLogger("rollcall")

# Worst first. The page and the CLI sort by this order.
STATUSES = ("down", "degraded", "unknown", "unreachable", "maintenance", "up", "unmonitored")
PROBLEMS = frozenset({"down", "degraded", "unknown", "unreachable"})
ALIVE = frozenset({"up", "degraded"})

Results = dict[str, list[dict[str, str]]]


def observe(results: list[dict[str, str]]) -> str:
    """Status from a device's own checks, ignoring everything around it."""
    outcomes = {r["result"] for r in results}
    if not outcomes:
        return "unmonitored"
    if outcomes == {"ok"}:
        return "up"
    if "ok" in outcomes:
        return "degraded"
    return "unknown" if "error" in outcomes else "down"


def evaluate(devices: dict[str, Device], results: Results) -> dict[str, tuple[str, str]]:
    """Final (status, detail) per device, with maintenance and parents applied."""
    observed = {name: observe(results[name]) for name in devices}
    final = {}
    for name, device in devices.items():
        status = observed[name]
        shown = [r for r in results[name] if r["result"] != "ok"] or results[name][:1]
        by_reason: dict[str, list[str]] = {}
        for r in shown:
            by_reason.setdefault(r["detail"], []).append(r["check"])
        detail = "; ".join(f"{', '.join(names)}: {why}" for why, names in by_reason.items())
        if device.maintenance:
            status, detail = "maintenance", device.maintenance
        elif status in ("down", "unknown"):
            cause = _cause(device, devices, observed)
            if cause:
                status, detail = "unreachable", f"behind {cause}, which is {observed[cause]}"
        final[name] = (status, detail)
    return final


def _cause(device: Device, devices: dict[str, Device], observed: dict[str, str]) -> str | None:
    """The furthest ancestor in the unbroken run of dead ones above this device."""
    cause, parent = None, device.parent
    while parent and observed[parent] not in ALIVE:
        if observed[parent] != "unmonitored":
            cause = parent
        parent = devices[parent].parent
    return cause


class Monitor:
    def __init__(self, path: str | Path, store: Store):
        self.path = path
        self.store = store
        self.inventory: Inventory = load(path)
        self.config_error: str | None = None
        self.file_lock = threading.Lock()  # held while the page reads or writes the inventory
        self.hurry = threading.Event()     # set to start the next cycle without waiting
        self.snapshot: dict[str, Any] = self._snapshot({}, {}, None)

    def cycle(self) -> dict[str, Any]:
        self._reload()
        devices = self.inventory.devices
        with ThreadPoolExecutor(self.inventory.workers) as pool:
            pending = {
                name: [pool.submit(check.run, device) for check in device.checks]
                for name, device in devices.items()
            }
            results = {name: [f.result() for f in futures] for name, futures in pending.items()}
        final = evaluate(devices, results)
        now = time.time()
        alive = {name for name in devices if observe(results[name]) in ALIVE}
        self.store.record(final, alive, now)
        self.snapshot = self._snapshot(results, final, now)
        return self.snapshot

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            started = time.monotonic()
            self.hurry.clear()
            try:
                self.cycle()
            except Exception:
                log.exception("cycle failed")
            self.hurry.wait(max(1.0, self.inventory.interval - (time.monotonic() - started)))

    @property
    def stale(self) -> bool:
        """True when no cycle has finished recently, so the data cannot be trusted."""
        updated = self.snapshot["updated"]
        return updated is None or time.time() - updated > max(30, 3 * self.inventory.interval)

    def _reload(self) -> None:
        """Pick up edits. A broken file keeps the last good inventory running."""
        try:
            with self.file_lock:
                self.inventory, error = load(self.path), None
        except ConfigError as exc:
            error = str(exc)
        if error and error != self.config_error:
            log.error("inventory not reloaded: %s", error)
        self.config_error = error

    def _snapshot(self, results, final, now) -> dict[str, Any]:
        state = self.store.state()
        devices = []
        for name, (status, detail) in final.items():
            device = asdict(self.inventory.devices[name])
            device.update(state[name], status=status, detail=detail, checks=results[name],
                          missing_info=self.inventory.devices[name].missing_info)
            devices.append(device)
        counts = Counter(d["status"] for d in devices)
        return {
            "updated": now,
            "interval": self.inventory.interval,
            "config_error": self.config_error and "details are in the log, or run `rollcall validate`",
            "statuses": STATUSES,
            "counts": {status: counts[status] for status in STATUSES},
            "info_fields": list(dict.fromkeys(
                key for d in devices for key in (*d["required_info"], *d["info"]))),
            "devices": devices,
            "events": self.store.events(self.inventory.devices),
        }
