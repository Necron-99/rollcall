"""The checks a device can have.

A check is a function decorated with @check. It receives the device plus any
options from the inventory, runs a command through run(), and then:

    returns a short detail string    the device passed
    raises CheckFailed(reason)       the device did not answer correctly
    raises CheckError(reason)        we could not find out (missing tool, dead jump host)

Because everything goes through run(), every check also works over an SSH jump
host (`via:`) with no extra code. Options are validated against the function's
signature when the inventory loads.
"""

from __future__ import annotations

import inspect
import os
import re
import shlex
import subprocess
import threading
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from .config import Device


class CheckFailed(Exception):
    """The device did not answer, or answered wrongly."""


class CheckError(Exception):
    """The check itself could not run, so the device's state is not known."""


REGISTRY: dict[str, Callable[..., str]] = {}

SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5")
# sshd drops unauthenticated connections past 10 by default (MaxStartups).
_SSH_SLOTS = threading.BoundedSemaphore(8)


def check(func: Callable[..., str]) -> Callable[..., str]:
    REGISTRY[func.__name__] = func
    return func


@dataclass(frozen=True)
class Check:
    """One configured check, e.g. `tcp` with port 22."""

    name: str
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        """Shown on the page, so without the arguments and URLs that can carry credentials."""
        if self.name == "command":
            return " ".join([self.name, *shlex.split(str(self.options["line"]))[:1]])
        if "url" in self.options or "key" in self.options:
            return self.name
        return " ".join([self.name, *(str(v) for v in self.options.values())])

    def run(self, device: Device) -> dict[str, str]:
        try:
            result, detail = "ok", REGISTRY[self.name](device, **self.options)
        except CheckFailed as exc:
            result, detail = "failed", str(exc)
        except Exception as exc:  # a broken check must not stop the others
            result, detail = "error", str(exc) or type(exc).__name__
        return {"check": self.label, "result": result, "detail": detail}


def parse(spec: Any) -> Check:
    """Accepts `ping`, `tcp: 22` (fills the first option) or `tcp: {port: 22}`."""
    if isinstance(spec, str):
        name, value = spec, {}
    elif isinstance(spec, dict) and len(spec) == 1:
        name, value = next(iter(spec.items()))
    else:
        raise ValueError(f"a check is a name or a single `name: options` pair, not {spec!r}")
    if name not in REGISTRY:
        raise ValueError(f"unknown check {name!r} (available: {', '.join(sorted(REGISTRY))})")

    signature = inspect.signature(REGISTRY[name])
    option_names = list(signature.parameters)[1:]
    if value is None:
        value = {}
    elif not isinstance(value, dict):
        if not option_names:
            raise ValueError(f"check {name!r} takes no options")
        value = {option_names[0]: value}
    try:
        signature.bind(None, **value)
    except TypeError as exc:
        raise ValueError(f"check {name!r}: {exc}") from None
    return Check(name, value)


def run(device: Device, *argv: Any) -> tuple[int, str]:
    """Run a command here, or on the device's jump host. Returns (exit code, output)."""
    command = [str(arg) for arg in argv]
    tool = command[0]
    if device.via:
        command = [*SSH, "--", device.via, shlex.join(command)]
    try:
        with _SSH_SLOTS if device.via else nullcontext():
            done = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                timeout=device.timeout + 10,
                env={**os.environ, "LC_ALL": "C"},
            )
    except FileNotFoundError:
        raise CheckError(f"{command[0]} is not installed") from None
    except subprocess.TimeoutExpired:
        raise CheckError(f"{tool} did not finish in time") from None

    output = done.stdout.strip()
    if device.via and done.returncode == 255:
        raise CheckError(f"jump host {device.via}: {last_line(output) or 'ssh failed'}")
    if done.returncode in (126, 127):
        raise CheckError(f"{tool} cannot run{' on ' + device.via if device.via else ''}")
    return done.returncode, output


def last_line(text: str) -> str:
    return text.splitlines()[-1].strip() if text else ""


# --- The checks -------------------------------------------------------------


@check
def ping(device: Device, count: int = 2) -> str:
    """At least one of `count` echo requests is answered."""
    code, output = run(device, "ping", "-c", count, "-W", device.timeout, device.host)
    if code == 1:
        raise CheckFailed("no reply")
    if code:
        raise CheckError(last_line(output).removeprefix("ping: ") or f"ping exited {code}")
    average = re.search(r"= [\d.]+/([\d.]+)/", output)
    return f"{float(average[1]):.1f} ms" if average else "replied"


@check
def tcp(device: Device, port: int) -> str:
    """A TCP port accepts connections."""
    code, _ = run(device, "nc", "-z", "-w", device.timeout, device.host, port)
    if code:
        raise CheckFailed("not accepting connections")
    return "open"


@check
def http(device: Device, url: str = "https://{host}/", status: int | None = None,
         insecure: bool = False) -> str:
    """A URL answers with `status`, or with anything below 400 if not given."""
    code, output = run(
        device, "curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "--noproxy", "*",
        "-m", device.timeout, *(["-k"] if insecure else []), "--",
        url.replace("{host}", device.host),
    )
    if code:
        reason = re.search(r"curl: \(\d+\) (.+?)(?: after \d+ ms.*?)?(?:000)?$", output, re.MULTILINE)
        raise CheckFailed(reason[1] if reason else f"curl exited {code}")
    answered = int(output[-3:])
    if answered != status if status else answered >= 400:
        raise CheckFailed(f"HTTP {answered}")
    return f"HTTP {answered}"


@check
def patches(device: Device, key: str = "/var/lib/rollcall/.ssh/patch-status") -> str:
    """No security update or reboot is waiting. Set the machine up with patch-status.sh first."""
    # The host keys enroll recorded sit beside the key, so this works whoever runs it.
    known_hosts = os.path.join(os.path.dirname(key), "known_hosts")
    code, output = run(device, *SSH, "-o", f"UserKnownHostsFile={known_hosts}",
                       "-o", "IdentitiesOnly=yes", "-i", key, "--",
                       f"patch-status@{device.host}")
    if code:
        raise CheckFailed(last_line(output) or f"ssh exited {code}")
    return last_line(output)


@check
def command(device: Device, line: str) -> str:
    """Any command that exits 0 when healthy, including Nagios-style plugins."""
    code, output = run(device, *(a.replace("{host}", device.host) for a in shlex.split(line)))
    if code:
        raise CheckFailed(last_line(output) or f"exited {code}")
    return last_line(output) or "ok"
