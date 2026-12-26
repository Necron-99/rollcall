"""Read-only web page, JSON API and Prometheus metrics."""

from __future__ import annotations

import csv
import io
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .monitor import STATUSES, Monitor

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


def make_server(monitor: Monitor, host: str, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # seconds, so idle connections cannot pile up
        server_version, sys_version = "Rollcall", ""

        def do_GET(self):
            route = ROUTES.get(self.path.split("?")[0])
            code, kind, body = route(monitor) if route else (404, "text/plain", "not found\n")
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; connect-src 'self'; img-src data:; "
                             "style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                             "frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer((host, port), Handler)
