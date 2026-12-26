"""Run with: python -m unittest"""

import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from rollcall import checks
from rollcall.config import ConfigError, Device, load
from rollcall.monitor import Monitor, evaluate
from rollcall.store import Store

OK = {"check": "ping", "result": "ok", "detail": "1 ms"}
FAILED = {"check": "ping", "result": "failed", "detail": "no reply"}
ERROR = {"check": "ping", "result": "error", "detail": "no route"}
DEVICE = Device("a", "g", "t", "192.0.2.1")
VIA = Device("a", "g", "t", "192.0.2.1", via="bastion")


def finished(code, output=""):
    return mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], code, output))


class InventoryCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "inventory.yaml"

    def write(self, text):
        self.path.write_text(textwrap.dedent(text))
        return self.path

    def load(self, text):
        return load(self.write(text)).devices


class ConfigTest(InventoryCase):
    def test_example_is_valid(self):
        example = load(Path(__file__).parent.parent / "inventory.example.yaml").devices
        self.assertIsNone(example["core-switch"].parent)
        self.assertEqual(example["app-01"].parent, "core-switch")
        self.assertEqual(example["core-switch"].info["location"], "Rack 1")

    def test_layers(self):
        devices = self.load("""
            defaults: {timeout: 5, info: {a: 1}}
            types: {t: {checks: [ping], timeout: 4, info: {b: 2}}}
            groups:
              g:
                type: t
                extra_checks: [tcp: 1]
                devices:
                  x:
                  y: {timeout: 3, extra_checks: [tcp: {port: 2}], info: {a: 9}}
            """)
        self.assertEqual((devices["x"].host, devices["x"].timeout), ("x", 4))
        self.assertEqual(devices["y"].timeout, 3)
        self.assertEqual([c.label for c in devices["y"].checks], ["ping", "tcp 1", "tcp 2"])
        self.assertEqual(devices["y"].info, {"a": 9, "b": 2})
        self.assertEqual(devices["x"].info, {"a": 1, "b": 2})

    def test_missing_info(self):
        devices = self.load("""
            types: {t: {required_info: [serial, location]}}
            groups: {g: {type: t, info: {location: here}, devices: {a: , b: {info: {serial: 1}}}}}
            """)
        self.assertEqual(devices["a"].missing_info, ["serial"])
        self.assertEqual(devices["b"].missing_info, [])

    def test_mistakes_are_named(self):
        def group(body, checks="[ping]"):
            return f"types: {{t: {{checks: {checks}}}}}\ngroups: {{g: {{type: t, devices: {body}}}}}"
        cases = {
            "unknown key 'hots'": group("{a: {hots: b}}"),
            "'a' appears twice": group("{a: {}, a: {}}"),
            "not in the inventory": group("{a: {parent: b}}"),
            "parent loop": group("{a: {parent: b}, b: {parent: a}}"),
            "type 'z' is not defined": group("{a: {type: z}}"),
            "unknown check 'pong'": group("{a: {}}", "[pong]"),
            "missing a required argument": group("{a: {}}", "[tcp]"),
            "unexpected keyword": group("{a: {}}", "[tcp: {port: 1, x: 2}]"),
            "cannot start with '-'": group("{a: {host: -f}}"),
            "url must start": group("{a: {url: 'javascript:x'}}"),
            "'admin password' looks like a secret": group("{a: {info: {admin password: hunter2}}}"),
            "notes: this looks like it contains a secret": group("{a: {notes: 'token=hunter2'}}"),
            "inventory > groups > g > devices > a > url": group("{a: {url: 'http://u:hunter2@h/'}}"),
            "timeout must be a int": group("{a: {timeout: soon}}"),
            "interval must be at least 1": "settings: {interval: 0}",
            "interval must be at most 299": "settings: {interval: 300}",
        }
        for message, text in cases.items():
            with self.subTest(message), self.assertRaises(ConfigError) as caught:
                self.load(text)
            self.assertIn(message, str(caught.exception))
            self.assertNotIn("hunter2", str(caught.exception))


class EvaluateTest(unittest.TestCase):
    def statuses(self, spec):
        """spec: {name: (parent, results, maintenance)}"""
        devices = {n: Device(n, "g", "t", n, parent=p, maintenance=m)
                   for n, (p, _, m) in spec.items()}
        final = evaluate(devices, {n: r for n, (_, r, _) in spec.items()})
        self.details = {n: d for n, (_, d) in final.items()}
        return {n: s for n, (s, _) in final.items()}

    def test_own_checks(self):
        self.assertEqual(self.statuses({
            "up": (None, [OK, OK], None), "part": (None, [OK, FAILED], None),
            "down": (None, [FAILED, FAILED], None), "unknown": (None, [ERROR, FAILED], None),
            "asset": (None, [], None), "fixing": (None, [FAILED], "disk"),
        }), {"up": "up", "part": "degraded", "down": "down", "unknown": "unknown",
             "asset": "unmonitored", "fixing": "maintenance"})

    def test_root_cause_through_the_tree(self):
        self.assertEqual(self.statuses({
            "router": (None, [FAILED], None), "switch": ("router", [FAILED], None),
            "server": ("switch", [FAILED], None), "alive": ("switch", [OK], None),
        }), {"router": "down", "switch": "unreachable", "server": "unreachable", "alive": "up"})
        self.assertIn("behind router", self.details["server"])

    def test_live_parent_means_really_down(self):
        self.assertEqual(self.statuses({
            "router": (None, [FAILED], None), "switch": ("router", [OK], None),
            "server": ("switch", [FAILED], None)})["server"], "down")

    def test_parent_in_maintenance_still_explains_children(self):
        self.assertEqual(self.statuses({
            "switch": (None, [FAILED], "firmware"),
            "server": ("switch", [FAILED], None)})["server"], "unreachable")


class CheckTest(unittest.TestCase):
    def outcome(self, spec, device, code, output=""):
        with finished(code, output) as run:
            result = checks.parse(spec).run(device)
        self.argv = run.call_args.args[0]
        return result["result"], result["detail"]

    def test_ping(self):
        reply = "rtt min/avg/max/mdev = 0.1/0.25/0.3/0.0 ms"
        self.assertEqual(self.outcome("ping", DEVICE, 0, reply), ("ok", "0.2 ms"))
        self.assertEqual(self.outcome("ping", DEVICE, 1)[0], "failed")
        self.assertEqual(self.outcome("ping", DEVICE, 2, "bad name"), ("error", "bad name"))

    def test_http(self):
        self.assertEqual(self.outcome("http", DEVICE, 0, "200")[0], "ok")
        self.assertEqual(self.argv[-1], "https://192.0.2.1/")
        self.assertEqual(self.outcome("http", DEVICE, 0, "503"), ("failed", "HTTP 503"))
        self.assertEqual(self.outcome({"http": {"status": 401}}, DEVICE, 0, "401")[0], "ok")
        self.assertEqual(self.outcome({"http": {"status": 401}}, DEVICE, 0, "200")[0], "failed")

    def test_labels_hide_arguments(self):
        self.assertEqual(checks.parse({"command": "check_snmp -C hunter2 {host}"}).label,
                         "command check_snmp")
        self.assertEqual(checks.parse({"http": {"url": "https://{host}/?k=hunter2"}}).label, "http")
        self.assertEqual(checks.parse({"tcp": 22}).label, "tcp 22")

    def test_patches(self):
        self.assertEqual(self.outcome("patches", DEVICE, 0, "ok, 2 other updates"),
                         ("ok", "ok, 2 other updates"))
        self.assertEqual(self.argv[-1], "patch-status@192.0.2.1")
        self.assertIn("UserKnownHostsFile=/var/lib/rollcall/.ssh/known_hosts", self.argv)
        waiting = "3 security updates waiting, 0 other updates"
        self.assertEqual(self.outcome("patches", DEVICE, 1, waiting), ("failed", waiting))
        self.assertEqual(self.outcome("patches", DEVICE, 255)[0], "failed")
        self.assertEqual(checks.parse({"patches": "/some/key"}).label, "patches")

    def test_jump_host(self):
        self.assertEqual(self.outcome({"tcp": 22}, VIA, 0)[0], "ok")
        self.assertEqual(self.argv[-2:], ["bastion", "nc -z -w 2 192.0.2.1 22"])
        self.assertEqual(self.outcome({"tcp": 22}, VIA, 1)[0], "failed")
        self.assertEqual(self.outcome({"tcp": 22}, VIA, 255)[0], "error")

    def test_jump_host_arguments_are_quoted(self):
        self.outcome({"command": "check '{host}; reboot'"}, VIA, 0)
        self.assertEqual(self.argv[-1], "check '192.0.2.1; reboot'")


class MonitorTest(InventoryCase):
    GOOD = "types: {t: {checks: [ping]}}\ngroups: {g: {type: t, devices: {a: }}}"

    def test_history_and_bad_reload(self):
        monitor = Monitor(self.write(self.GOOD), Store())
        with finished(0):
            first = monitor.cycle()["devices"][0]
        with finished(1):
            self.write("groups: [")
            snapshot = monitor.cycle()
        device = snapshot["devices"][0]
        self.assertEqual(device["status"], "down")
        self.assertEqual(device["last_seen"], first["last_seen"])
        self.assertTrue(snapshot["config_error"])
        self.assertEqual([(e["old"], e["new"]) for e in snapshot["events"]], [("up", "down")])
        with finished(1):
            self.write(self.GOOD)
            again = monitor.cycle()
        self.assertIsNone(again["config_error"])
        self.assertEqual(again["devices"][0]["since"], device["since"])

    def test_removed_device_leaves_recent_changes(self):
        both = self.GOOD.replace("{a: }", "{a: , b: }")
        monitor = Monitor(self.write(both), Store())
        for code in (0, 1):
            with finished(code):
                snapshot = monitor.cycle()
        self.assertEqual({e["device"] for e in snapshot["events"]}, {"a", "b"})
        self.write(self.GOOD)
        with finished(1):
            snapshot = monitor.cycle()
        self.assertEqual([e["device"] for e in snapshot["events"]], ["a"])

    def test_interval_change_is_picked_up(self):
        monitor = Monitor(self.write(self.GOOD), Store())
        self.assertEqual(monitor.inventory.interval, 60)
        self.write("settings: {interval: 299}\n" + self.GOOD)
        with finished(0):
            self.assertEqual(monitor.cycle()["interval"], 299)


if __name__ == "__main__":
    unittest.main()
