# Rollcall

An inventory of the equipment you are responsible for, and whether each piece is answering.
It runs inside your network. Python 3.10+ on Linux; PyYAML is the only Python dependency.

The inventory is one YAML file. It describes your network, so keep it out of public repositories;
`.gitignore` already leaves `inventory.yaml` out of this one. The page is read-only unless you
[turn editing on](#editing-on-the-page).

[DECISIONS.md](DECISIONS.md) records why it works the way it does.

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
`rollcall`. Rollcall itself stays on 127.0.0.1. The certificate is self-signed, so your browser
warns about it until you trust it. First compare its SHA-256 fingerprint with the one printed.

- **Firefox**: it can't import this certificate as trusted, because it isn't a certificate
  authority. On the warning, open **Advanced**, view the certificate to compare the fingerprint,
  then accept the risk to add an exception.
- **Other browsers**: copy `/etc/nginx/rollcall.crt` to your computer and add it to the system's
  trusted certificates.

Afterwards:

- Reserve the machine's address in your router. For a new address or name, or when the certificate
  expires after 825 days, run `https.sh` again and trust the new certificate.
- To change the password, delete `/etc/nginx/rollcall.htpasswd` and run `https.sh` again.
- To remove it: `sudo rm /etc/nginx/sites-enabled/rollcall && sudo systemctl restart nginx`.

An SSH tunnel is still tighter: it needs a key rather than a password, and opens no extra port.

## Editing on the page

Off by default. Once the login above works:

    sudo ./editing.sh on                    # or: off

**Add device** and an **Edit** button in each device's details then appear for anyone signed in. You
can add, change, rename and remove devices. A rename also updates the devices behind it, but starts
the device's history afresh. Groups, types, checks, `via` and moving a device to another group stay
in the file, which you can keep editing by hand. Only the changed values are rewritten, so comments
and layout survive.

Each save first copies the file to `/var/lib/rollcall/backups`, which holds the last 50. To go back:

    sudo ls /var/lib/rollcall/backups
    sudo cp /var/lib/rollcall/backups/<file> /etc/rollcall/inventory.yaml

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
- **Service**: it runs as its own user, with no privilege beyond sending pings. With editing on, it can
  also write `inventory.yaml`, and nothing else beside it.
- **Editing**: needs the login. The page cannot set checks or `via`, so it cannot be used to run
  commands. Whoever has the password can point the existing checks at other addresses, though.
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

## The page

Each group rolls up to its heading while everything in it is fine, and opens by itself when
something is down, degraded, unknown or unreachable. Click a heading to choose for yourself; your
browser remembers. A rolled-up group still shows its problems. Filtering and the Inventory view
always show everything.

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

## Patch levels

`patches` passes when a Debian or Ubuntu machine has no security update or reboot waiting and has
refreshed its package lists in the last 3 days. Otherwise the machine shows as degraded, with the
reason. It covers apt packages only, not container images, snaps or firmware.

Set the machines up from the Rollcall machine, as your normal user, using the addresses in your
inventory. You need a login with sudo on each:

    ./patch-status.sh enroll you@192.0.2.11 you@192.0.2.12

Then add the check to their type or group:

    server: {checks: [ping], extra_checks: [patches]}

Rollcall gets one SSH key. On each machine it belongs to an unprivileged user, works only from
Rollcall's address, and can only print one line of status, so give the Rollcall machine a fixed
address. Each check is one SSH login in the machine's log. `sudo patch-status uninstall` on a
machine undoes all of it.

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

## License

[MIT Non-AI](LICENSE): reuse it freely, but not to train AI or in a dataset for that. It is not a
standard open source license.
