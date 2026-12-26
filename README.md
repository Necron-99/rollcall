# Rollcall

An inventory of the equipment you are responsible for, and whether each piece is answering.
It runs inside your network. Python 3.10+ on Linux; PyYAML is the only Python dependency.

The inventory is one YAML file. It describes your network, so keep it out of public repositories;
`.gitignore` already leaves `inventory.yaml` out of this one. The page is read-only.

## Try it

    sudo apt install python3-yaml
    cp inventory.example.yaml inventory.yaml    # then edit
    python3 -m rollcall validate                # check the file
    python3 -m rollcall once                    # one pass, exit 1 on problems
    python3 -m rollcall serve                   # http://127.0.0.1:8420

The checks call `ping`, `nc`, `curl` and `ssh`, so install the ones you use.

## Run it at boot (Raspberry Pi, or any Debian or Ubuntu machine)

Use an always-on machine inside the network, ideally one that is not itself being monitored.
It needs Python 3.10+, so Raspberry Pi OS Bookworm or later.

    sudo apt install git
    git clone https://github.com/Necron-99/rollcall.git
    cd rollcall
    cp inventory.example.yaml inventory.yaml    # first install only, then edit
    sudo ./install.sh --lan

The page is then at `http://<its address>:8420` for everyone on the network. There is no login,
and the page shows hosts, notes and info. Leave out `--lan` to keep it on that machine only and
reach it with `ssh -L 8420:localhost:8420 yourserver`, or over HTTPS with a login as below.

After that, edit `/etc/rollcall/inventory.yaml`, then check it with `sudo rollcall validate`.
Changes are picked up without a restart. To update Rollcall, run `git pull` in the folder and then
the same `install.sh` command. Your inventory and history are kept.

## HTTPS and a login

Install without `--lan`, then:

    sudo ./https.sh                         # add DNS names for the page, if it has any

This puts nginx in front of Rollcall on port 443 and asks you to choose a password for the user
`rollcall`. Rollcall itself stays on 127.0.0.1. The certificate is self-signed, so copy
`/etc/nginx/rollcall.crt` to your computer and trust it there, after comparing its fingerprint
with the one printed.

- Reserve the machine's address in your router. For a new address or name, or when the certificate
  expires after 825 days, run `https.sh` again and trust the new certificate.
- To change the password, delete `/etc/nginx/rollcall.htpasswd` and run `https.sh` again.
- To remove it: `sudo rm /etc/nginx/sites-enabled/rollcall && sudo systemctl restart nginx`.

An SSH tunnel is still tighter: it needs a key rather than a password, and opens no extra port.

## Security

- **Secrets**: the page shows the inventory, so keep credentials out of it. Rollcall refuses an
  inventory that seems to contain one, but it can only catch the obvious forms. A `command` check
  that needs a credential should read it from a file only the `rollcall` user can open.
- **What is shown**: `command` arguments and custom `http` URLs stay off the page. The last line
  a command prints does not. Inventory errors are detailed in the log only.
- **Software**: `install.sh` takes everything from the system's own packages and nothing from
  PyPI, so normal system updates patch it all. `sudo apt install unattended-upgrades` makes
  security updates automatic.
- **This repository**: GitHub scans the code with CodeQL and watches for leaked secrets and
  vulnerable dependencies. It cannot see the packages on your machine; system updates cover those.
- **Service**: it runs as its own user, with no privilege beyond sending pings.
- **No login or HTTPS** with `--lan`: anyone on the network can read the page. `https.sh` adds both,
  but anyone on the network can still reach the login prompt. nginx slows password guessing
  and answers private addresses only.

## Statuses

| Status | Meaning |
|---|---|
| down | Every check failed |
| degraded | Some checks failed |
| unknown | Could not tell: missing tool, bad hostname, dead jump host |
| unreachable | Not answering, and neither is the `parent` it sits behind |
| maintenance | `maintenance: "reason"` is set. Still checked, not reported as a problem |
| up | Every check passed |
| unmonitored | Has no checks; listed only |

## The inventory side

`info` holds any facts you want: serial, location, warranty, owner. `required_info` on a type
lists the ones every device of that type should have; gaps show on the page and in
`rollcall validate`. The Inventory button shows it all as a table, and `/inventory.csv`
exports it.

## How often it checks

`interval` under `settings` is the number of seconds between check cycles, from 1 to 299, so
always under 5 minutes. The default is 60. An edit takes effect after the current wait, with no
restart. The page refreshes itself every 10 seconds, or faster if `interval` is shorter.

## Adding things

**A device**: a line under its group. `host` defaults to the device name.

**A kind of device**: an entry under `types` with its checks. No code.

**A check**: use `command` for anything that exits 0 when healthy, such as a Nagios plugin:

    ups: {checks: [ping, command: "check_snmp -H {host} -o 1.3.6.1.2.1.33.1.2.1.0 -c 2"]}

or add a function to `rollcall/checks.py`. Its arguments become the YAML options:

    @check
    def dns(device, name: str) -> str:
        code, output = run(device, "dig", "+short", f"@{device.host}", name)
        if code or not output:
            raise CheckFailed("no answer")
        return last_line(output)

used as `- dns: example.internal`. Checks that go through `run()` also work with `via`.

## Networks you can only reach through a jump host

Set `via: user@host` on a group. The checks then run on that host over SSH, so it needs
`ping`, `nc` or `curl`. The service user needs a key and a known host key:

    sudo -u rollcall ssh-keygen -t ed25519
    sudo -u rollcall ssh user@host true

## Other endpoints

- `/api/status`: everything on the page, as JSON
- `/metrics`: Prometheus. Alert on `rollcall_device_status{status="down"} == 1`
- `/healthz`: 503 when checks have stopped running

Rollcall sends no alerts itself.

## Tests

    python -m unittest
