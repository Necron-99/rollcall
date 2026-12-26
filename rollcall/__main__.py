from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from pathlib import Path

from .config import ConfigError, load
from .edit import Editor
from .monitor import PROBLEMS, STATUSES, Monitor
from .store import Store
from .web import make_server


def validate(args) -> int:
    inventory = load(args.inventory)
    print(f"{args.inventory}: ok, {len(inventory.devices)} devices")
    for device in inventory.devices.values():
        if device.missing_info:
            print(f"  {device.name}: missing {', '.join(device.missing_info)}")
    return 0


def once(args) -> int:
    devices = Monitor(args.inventory, Store()).cycle()["devices"]
    devices.sort(key=lambda d: STATUSES.index(d["status"]))
    width = max((len(d["name"]) for d in devices), default=0)
    for d in devices:
        print(f"{d['status']:<12} {d['name']:<{width}}  {d['detail']}")
    return int(any(d["status"] in PROBLEMS for d in devices))


def serve(args) -> int:
    monitor = Monitor(args.inventory, Store(args.db))
    editor = Editor(monitor, Path(args.db).parent / "backups") if args.edit_key else None
    server = make_server(monitor, args.host, args.port, editor, args.edit_key)
    stop = threading.Event()
    threading.Thread(target=monitor.run, args=(stop,), daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    logging.info("watching %d devices, http://%s:%d",
                 len(monitor.inventory.devices), args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        monitor.hurry.set()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="rollcall", description=__import__("rollcall").__doc__)
    parser.add_argument("-i", "--inventory", default="inventory.yaml")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("validate", help="check the inventory file").set_defaults(func=validate)
    commands.add_parser("once", help="check everything once, exit 1 on problems").set_defaults(
        func=once)
    server = commands.add_parser("serve", help="keep checking and serve the status page")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8420)
    server.add_argument("--db", default="rollcall.db")
    server.add_argument("--edit-key", type=Path, metavar="FILE",
                        help="let requests carrying the key in this file edit the inventory")
    server.set_defaults(func=serve)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"{args.inventory}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
