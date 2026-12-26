"""Web page, JSON API and Prometheus metrics.

Everything is read-only, except that a request which proves it came through the login can edit
the inventory, if that is turned on.
"""

from __future__ import annotations

import csv
import hmac
import io
import json
import logging
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .edit import Conflict, EditError, Editor
from .monitor import STATUSES, Monitor

log = logging.getLogger("rollcall")

MAX_BODY = 65536  # bytes, the same as in nginx.conf
PAGE = Path(__file__).with_name("index.html")


def _page(monitor: Monitor):
    return 200, "text/html; charset=utf-8", PAGE.read_text(encoding="utf-8")


def _status(monitor: Monitor):
    return 200, "application/json", json.dumps(
        {**monitor.snapshot, "stale": monitor.stale}, default=str)


def _health(monitor: Monitor):
    return (503, "text/plain", "stale\n") if monitor.stale else (200, "text/plain", "ok\n")


def _metrics(monitor: Monitor):
    snapshot = monitor.snapshot
    lines = ["# TYPE rollcall_device_status gauge"]
    for device in snapshot["devices"]:
        labels = ",".join(f"{k}={json.dumps(device[v], ensure_ascii=False)}" for k, v in
                          (("device", "name"), ("group", "group"), ("type", "type")))
        lines += [f'rollcall_device_status{{{labels},status="{status}"}} '
                  f'{int(device["status"] == status)}' for status in STATUSES]
    lines += ["# TYPE rollcall_last_cycle_timestamp_seconds gauge",
              f"rollcall_last_cycle_timestamp_seconds {snapshot['updated'] or 0}",
              "# TYPE rollcall_inventory_valid gauge",
              f"rollcall_inventory_valid {int(snapshot['config_error'] is None)}"]
    return 200, "text/plain; version=0.0.4; charset=utf-8", "\n".join(lines) + "\n"


CSV_FIELDS = ("group", "name", "type", "host", "status", "last_seen", "notes")


def _csv(monitor: Monitor):
    snapshot = monitor.snapshot
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([*CSV_FIELDS, *snapshot["info_fields"]])
    for device in snapshot["devices"]:
        seen = device["last_seen"]
        row = {**device, "last_seen": seen and time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seen))}
        writer.writerow([*(row[f] for f in CSV_FIELDS),
                         *(device["info"].get(f) for f in snapshot["info_fields"])])
    return 200, "text/csv; charset=utf-8", out.getvalue()


ROUTES = {"/": _page, "/inventory.csv": _csv, "/api/status": _status,
          "/metrics": _metrics, "/healthz": _health}


def _problem(code: int, message: str):
    return code, "application/json", json.dumps({"error": message})


def make_server(monitor: Monitor, host: str, port: int, editor: Editor | None = None,
                key_file: Path | None = None) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # seconds, so idle connections cannot pile up
        server_version, sys_version = "Rollcall", ""

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/api/edit":
                return self._answer(*self._edit(lambda: editor.form()))
            route = ROUTES.get(path)
            self._answer(*(route(monitor) if route else (404, "text/plain", "not found\n")))

        def do_POST(self):
            length = self.headers.get("Content-Length", "")
            if not length.isdecimal() or int(length) > MAX_BODY:
                return self._answer(*_problem(413, "The request is too large."))
            body = self.rfile.read(int(length))
            if self.path != "/api/edit":
                return self._answer(404, "text/plain", "not found\n")
            # Browsers send a saved login along with requests that other websites start.
            if (self.headers.get("Origin") != f"https://{self.headers.get('Host')}"
                    or self.headers.get("Content-Type") != "application/json"):
                return self._answer(*_problem(403, "Only Rollcall's own page can edit."))
            self._answer(*self._edit(lambda: editor.save(json.loads(body))))

        def _logged_in(self) -> bool:
            """nginx adds the key after the login. Without it, a request came some other way."""
            try:
                key = key_file.read_bytes().strip()
            except OSError:
                return False
            sent = self.headers.get("X-Rollcall-Key", "").encode("latin-1", "replace")
            return len(key) >= 32 and hmac.compare_digest(sent, key)

        def _edit(self, action):
            if not editor or not self._logged_in():
                return _problem(403, "Editing is off, or this page was not opened through the login.")
            try:
                return 200, "application/json", json.dumps(action())
            except Conflict as exc:
                return _problem(409, str(exc))
            except EditError as exc:
                return _problem(422, str(exc))
            except ValueError:
                return _problem(400, "The request could not be read.")
            except OSError as exc:
                log.error("inventory not saved: %s", exc)
                return _problem(500, "The file could not be read or written. The log says why.")

        def _answer(self, code: int, kind: str, body: str) -> None:
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; connect-src 'self'; img-src data:; "
                             "style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                             "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer((host, port), Handler)
