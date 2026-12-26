"""Remembers status changes across restarts, in one SQLite file."""

from __future__ import annotations

import sqlite3
from typing import Any

KEEP_EVENTS_SECONDS = 90 * 86400

SCHEMA = """
CREATE TABLE IF NOT EXISTS state (
    device TEXT PRIMARY KEY, status TEXT NOT NULL, since REAL NOT NULL, last_seen REAL);
CREATE TABLE IF NOT EXISTS events (
    at REAL NOT NULL, device TEXT NOT NULL, old TEXT, new TEXT NOT NULL, detail TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_at ON events (at);
"""


class Store:
    def __init__(self, path: str = ":memory:"):
        # Created on the main thread, then used only by the monitor thread.
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(SCHEMA)

    def record(self, final: dict[str, tuple[str, str]], alive: set[str], now: float) -> None:
        before = self.state()
        with self.db:
            for device, (status, detail) in final.items():
                old = before.get(device, {})
                changed = old.get("status") != status
                if changed:
                    self.db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?)",
                                    (now, device, old.get("status"), status, detail))
                self.db.execute(
                    "INSERT OR REPLACE INTO state VALUES (?, ?, ?, ?)",
                    (device, status, now if changed else old["since"],
                     now if device in alive else old.get("last_seen")))
            self.db.execute("DELETE FROM events WHERE at < ?", (now - KEEP_EVENTS_SECONDS,))

    def state(self) -> dict[str, dict[str, Any]]:
        rows = self.db.execute("SELECT device, status, since, last_seen FROM state")
        return {d: {"status": s, "since": since, "last_seen": seen} for d, s, since, seen in rows}

    def events(self, limit: int = 30) -> list[dict[str, Any]]:
        """Recent changes, newest first. The first sighting of a device is not a change."""
        rows = self.db.execute(
            "SELECT at, device, old, new, detail FROM events WHERE old IS NOT NULL "
            "ORDER BY at DESC, rowid DESC LIMIT ?", (limit,))
        return [dict(zip(("at", "device", "old", "new", "detail"), row)) for row in rows]
