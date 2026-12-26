"""Editing the inventory from the page."""

import http.client
import json
import threading
import unittest
from unittest import mock

from rollcall.config import ConfigError, load, parse
from rollcall.edit import Conflict, EditError, Editor, change
from rollcall.monitor import Monitor
from rollcall.store import Store
from rollcall.web import make_server

from .test_rollcall import InventoryCase

TEXT = """\
# Top comment
defaults:
  checks: [ping]
types:
  server:
    required_info: [role, os]   # needed
    extra_checks: [command: "sh -c 'check {host}'"]
  switch:
groups:
  Rack:
    type: server
    parent: core
    info: {maker: Acme}
    devices:
      core: {type: switch, host: 192.0.2.1, info: {mac: "00:00:5E:00:53:01"}}   # the core
      # Two servers
      app:
        host: 192.0.2.2   # static
        info:
          role: Web   # public
          size: 10
        notes: |
          First line
          Second line

      db: {host: 192.0.2.3, extra_checks: [tcp: 5432], maintenance: true}
      bare:

  # The other room
  Lab:
    type: switch
    devices: {one: {host: 192.0.2.9}, two: }
"""


def diff(before, after):
    old, new = before.splitlines(), after.splitlines()
    return [f"-{x}" for x in old if x not in new] + [f"+{x}" for x in new if x not in old]


class ChangeTest(unittest.TestCase):
    def edit(self, device_name, /, group="Rack", **changes):
        """Sends what the form would: every field as shown, plus the changes."""
        device = parse(TEXT).devices[device_name]
        with mock.patch("rollcall.edit.Path.read_bytes", return_value=TEXT.encode()):
            shown = Editor(mock.MagicMock(path="x"), None).form()["devices"][device_name]
        shown["info"].update(changes.pop("info", {}))
        self.assertEqual(device.group, group)
        return change(TEXT, group, device_name, {"name": device_name, **shown, **changes})

    def test_saving_without_a_change_leaves_the_file_alone(self):
        for name, device in parse(TEXT).devices.items():
            with self.subTest(name):
                self.assertEqual(self.edit(name, device.group), TEXT)

    def test_only_the_changed_text_changes(self):
        cases = [
            ("core", dict(host="192.0.2.7"),
             ['-      core: {type: switch, host: 192.0.2.1, info: {mac: "00:00:5E:00:53:01"}}   # the core',
              '+      core: {type: switch, host: 192.0.2.7, info: {mac: "00:00:5E:00:53:01"}}   # the core']),
            ("app", dict(host="192.0.2.7"),
             ["-        host: 192.0.2.2   # static", "+        host: 192.0.2.7   # static"]),
            ("app", dict(info={"role": "Mail, web"}),
             ["-          role: Web   # public", "+          role: 'Mail, web'   # public"]),
            ("app", dict(info={"os": "Debian"}), ["+          os: Debian"]),
            ("app", dict(info={"size": ""}), ["-          size: 10"]),
            ("app", dict(notes=""),
             ["-        notes: |", "-          First line", "-          Second line"]),
            ("app", dict(notes="One\nTwo: #2"),
             ["-        notes: |", "-          First line", "-          Second line",
              '+        notes: "One\\nTwo: #2"']),
            ("app", dict(url="https://192.0.2.2/"), ["+        url: 'https://192.0.2.2/'"]),
            ("db", dict(maintenance=""),
             ["-      db: {host: 192.0.2.3, extra_checks: [tcp: 5432], maintenance: true}",
              "+      db: {host: 192.0.2.3, extra_checks: [tcp: 5432]}"]),
            ("bare", dict(info={"os": "yes"}), ["-      bare:", "+      bare: {info: {os: 'yes'}}"]),
            ("two", dict(group="Lab", host="192.0.2.8"),
             ["-    devices: {one: {host: 192.0.2.9}, two: }",
              "+    devices: {one: {host: 192.0.2.9}, two: {host: 192.0.2.8} }"]),
        ]
        for name, changes, expected in cases:
            with self.subTest(name, **changes):
                self.assertEqual(diff(TEXT, self.edit(name, **changes)), expected)

    def test_add(self):
        new = change(TEXT, "Rack", None, {"name": "new one", "host": "192.0.2.20", "type": "",
                                          "info": {"role": "Mail", "os": ""}})
        self.assertEqual(diff(TEXT, new), ["+      new one: {host: 192.0.2.20, info: {role: Mail}}"])
        self.assertLess(new.index("bare:"), new.index("new one"))
        self.assertEqual(parse(new).devices["new one"].parent, "core")
        self.assertIn("three: {type: server}", change(TEXT, "Lab", None, {"name": "three", "type": "server"}))
        empty = "types: {t: }\ngroups:\n  g:\n    type: t   # kind\n"
        for text in (empty, empty + "    devices:\n", empty + "    devices: {}   # none\n"):
            self.assertIn("x", parse(change(text, "g", None, {"name": "x"})).devices)

    def test_remove(self):
        self.assertEqual(diff(TEXT, change(TEXT, "Rack", "bare", None)), ["-      bare:"])
        without = change(TEXT, "Rack", "app", None)
        self.assertIn("# Two servers\n", without)
        self.assertNotIn("Second line", without)
        for group, name in (("Lab", "one"), ("Lab", "two")):
            self.assertNotIn(name, parse(change(TEXT, group, name, None)).devices)
        last = change("types: {t: }\ngroups: {g: {type: t, devices: {a: {host: h}}}}", "g", "a", None)
        self.assertEqual(parse(last).devices, {})

    def test_rename_follows_to_the_devices_behind_it(self):
        new = self.edit("core", name="core-switch")
        self.assertEqual(parse(new).devices["app"].parent, "core-switch")
        self.assertIn("# the core\n", new)

    def test_refusals(self):
        cases = {
            "not in the inventory": lambda: change(TEXT, "Rack", "core", None),
            "already is a device": lambda: self.edit("app", name="one"),
            "There is no group": lambda: change(TEXT, "Nope", None, {"name": "x"}),
            "There is no device": lambda: change(TEXT, "Lab", "app", None),
            "url must start": lambda: self.edit("app", url="javascript:alert(1)"),
            "is not defined": lambda: self.edit("app", type="nope"),
            "looks like a secret": lambda: self.edit("app", info={"admin password": "x"}),
            "Give the device a name": lambda: self.edit("app", name="a\nb"),
            "expected text": lambda: self.edit("app", info={"os": ["x"]}),
        }
        for message, action in cases.items():
            with self.subTest(message), self.assertRaisesRegex((ConfigError, EditError), message):
                action()

    def test_the_page_cannot_reach_commands(self):
        for field in ("checks", "extra_checks", "via", "timeout", "required_info"):
            with self.subTest(field), self.assertRaisesRegex(EditError, "cannot set"):
                self.edit("app", **{field: "command: id"})
        for host in ("$(id)", "a;id", "a b", "`id`", "-f", "a'b", "a\nb", "[1-9]"):
            with self.subTest(host), self.assertRaises((ConfigError, EditError)):
                self.edit("app", host=host)
        # Without a host, the name is what gets checked.
        with self.assertRaisesRegex(EditError, "the host can only"):
            change(TEXT, "Rack", None, {"name": "$(id)"})

    def test_layouts_it_cannot_handle_are_refused_not_damaged(self):
        shared = ("types: {t: }\ngroups:\n  g:\n    type: t\n    devices:\n"
                  "      a: &same {host: 192.0.2.1}\n      b: *same\n")
        with self.assertRaisesRegex(EditError, "by hand"):
            change(shared, "g", "b", {"name": "b", "host": "192.0.2.5"})


class SaveTest(InventoryCase):
    KEY = "k" * 64

    def setUp(self):
        super().setUp()
        self.path.write_text(TEXT)
        self.monitor = Monitor(self.path, Store())
        self.editor = Editor(self.monitor, self.path.parent / "backups")
        self.key = self.path.parent / "proxy.key"
        self.key.write_text(self.KEY + "\n")

    def request(self, **changes):
        return {"version": self.editor.form()["version"], "group": "Rack", "name": "bare",
                "device": None, **changes}

    def test_save_keeps_the_old_version(self):
        self.editor.save(self.request())
        self.assertNotIn("bare", load(self.path).devices)
        kept, = self.editor.backups.iterdir()
        self.assertEqual(kept.read_text(), TEXT)
        self.assertEqual(kept.stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.monitor.hurry.is_set())

    def test_only_the_latest_backups_stay(self):
        with mock.patch("rollcall.edit.KEEP_BACKUPS", 2):
            for name in "abc":
                self.editor.save(self.request(name=None, device={"name": name}))
        self.assertEqual(len(list(self.editor.backups.iterdir())), 2)

    def test_an_edit_made_elsewhere_wins(self):
        request = self.request()
        self.path.write_text(TEXT + "# by hand\n")
        with self.assertRaises(Conflict):
            self.editor.save(request)
        self.assertTrue(self.path.read_text().endswith("# by hand\n"))

    def test_a_broken_file_is_left_alone(self):
        self.path.write_text("groups: [")
        with self.assertRaises(Conflict):
            self.editor.form()

    def serve(self, *options):
        server = make_server(self.monitor, "127.0.0.1", 0, *options)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def send(method="POST", path="/api/edit", body=None, **headers):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
            sent = {"Host": "rollcall.test", "Origin": "https://rollcall.test",
                    "Content-Type": "application/json", "X-Rollcall-Key": self.KEY}
            sent.update({k.replace("_", "-"): v for k, v in headers.items()})
            connection.request(method, path, body, {k: v for k, v in sent.items() if v is not None})
            answer = connection.getresponse()
            return answer.status, answer.read().decode()
        return send

    def test_who_may_edit(self):
        send = self.serve(self.editor, self.key)
        body = json.dumps(self.request())
        for refused in ({"X_Rollcall_Key": None}, {"X_Rollcall_Key": "wrong"}, {"X_Rollcall_Key": ""},
                        {"Origin": None}, {"Origin": "https://evil.test"}, {"Origin": "null"},
                        {"Origin": "http://rollcall.test"}, {"Content_Type": "text/plain"}):
            with self.subTest(refused):
                self.assertEqual(send(body=body, **refused)[0], 403)
        self.assertEqual(send("GET", X_Rollcall_Key=None)[0], 403)
        self.assertEqual(send(body=body, path="/api/status")[0], 404)
        self.assertEqual(send(body="x" * 70000)[0], 413)
        self.assertEqual(send(body="{")[0], 400)
        self.assertEqual(send(body="[]")[0], 422)
        self.assertEqual(self.path.read_text(), TEXT)
        status, form = send("GET")
        self.assertEqual(status, 200)
        self.assertNotIn("sh -c", form)
        self.assertEqual(send(body=body)[0], 200)
        self.assertNotIn("bare", load(self.path).devices)
        self.assertEqual(send(body=body)[0], 409)

    def test_off_unless_turned_on(self):
        self.assertEqual(self.serve()("GET")[0], 403)
        self.key.write_text("\n")
        self.assertEqual(self.serve(self.editor, self.key)("GET", X_Rollcall_Key="")[0], 403)
        self.key.unlink()
        self.assertEqual(self.serve(self.editor, self.key)("GET")[0], 403)
        self.assertEqual(self.path.read_text(), TEXT)


if __name__ == "__main__":
    unittest.main()
