# Decisions

Why Rollcall is the way it is. Add an entry in the same change that makes a decision. If a decision
is reversed, keep the old entry and say what replaced it.

**By** says whose choice it was: *Owner* asked for it, *Claude* chose it while building.
"Not recorded" means that nobody wrote a reason down, so treat that choice as free to revisit.
"Inferred" marks a likely reason that was worked out afterwards from the code.
Leave out anything about a real network; this file is public.

## Purpose and design

### Run inside the network, as part health check and part inventory
- **Why:** the equipment can't be reached from the Internet, which hosted uptime monitors need.
- **By:** Owner, 2026-12-26

### Ping by default, other checks only where ping isn't enough
- **Why:** ping settles whether most equipment is alive.
- **By:** Owner, 2026-12-26

### Describe devices and device types in one YAML file, not in code
- **Why:** the app should be standardized, maintainable, DRY and easy to extend. Settings cascade from
  defaults to type to group to device, so nothing is repeated.
- **By:** Owner set the goals, Claude chose the file and the layers, 2026-12-26. Why YAML: not recorded.

### Flag missing details instead of rejecting or guessing them
- **Why:** inferred: an unknown role or model should stay visible until someone who knows fills it in.
- **By:** Owner for not guessing, Claude for `required_info`, 2026-12-26

### Python, with PyYAML as the only Python dependency
- **Why:** fewer dependencies mean less software that can turn out to be vulnerable. Why Python: not recorded.
- **By:** Claude, 2026-12-26. The owner's security rule now requires few dependencies.

### Every check runs a command through one function
- **Why:** checks then work the same locally and over an SSH jump host, with no extra code.
- **By:** Claude, 2026-12-26

### Show devices behind a dead `parent` as unreachable, not down
- **Why:** one failed switch should not look like many separate outages.
- **By:** Claude, 2026-12-26

### Read-only page
- **Why:** not recorded.
- **By:** Claude, 2026-12-26. Replaced by optional editing, see [Editing on the page](#editing-on-the-page).
  It is still the default.

### Roll groups up while they are fine, and open them when something is wrong
- **Why:** the owner asked for groups that roll up, to shorten the page. A problem must not be hidden
  by that, so a group with one opens by itself, and its heading names the problem even if it is
  closed by hand. That choice is kept in the browser, because the page is read-only.
- **By:** Owner for rolling up, Claude for the rest, 2026-12-26

### Leave removed devices out of Recent changes
- **Why:** the owner wanted devices taken off the inventory to leave the page. Their history stays in
  the database until it expires, so it returns if the device does.
- **By:** Owner for the page, Claude for keeping the history, 2026-12-26

### Keep status history in one SQLite file
- **Why:** status changes and "last answered" times should survive a restart. Why SQLite: not recorded.
- **By:** Claude, 2026-12-26

### Send no alerts, but expose Prometheus metrics
- **Why:** an existing Prometheus can do the alerting.
- **By:** Claude, 2026-12-26

### Refuse an inventory with a duplicate key
- **Why:** PyYAML would silently keep only the last one.
- **By:** Claude, 2026-12-26

## Timing

### Adjustable interval, 1 to 299 seconds
- **Why:** checks must be less than 5 minutes apart, and a local network puts no limit on how often.
- **By:** Owner, 2026-12-26

### One interval for all devices, 60 seconds by default
- **Why:** Claude read "variable" as one adjustable value. Per-device intervals were offered, not
  requested. Why 60: not recorded.
- **By:** Claude, 2026-12-26

### Keep the last good inventory when an edit is invalid
- **Why:** inferred: a typo should not stop the monitoring.
- **By:** Claude, 2026-12-26

## Security

### Security comes first
- **Why:** the owner's top priority: no secrets included by accident, and as little vulnerable
  software as possible.
- **By:** Owner, 2026-12-26

### Listen on localhost unless installed with `--lan`
- **Why:** the page has no login or encryption and lists the network's devices.
- **By:** Claude, 2026-12-26

### Refuse an inventory that seems to contain a credential
- **Why:** the page shows the inventory to anyone who can open it. The error names the place, never
  the value, because it ends up in logs. Only obvious forms are caught.
- **By:** Claude, 2026-12-26

### Keep command arguments, custom URLs and inventory error details off the page
- **Why:** each could carry a credential or quote part of the file.
- **By:** Claude, 2026-12-26

### Install only the system's own packages, nothing from PyPI
- **Why:** normal system updates then patch everything Rollcall uses.
- **By:** Claude, 2026-12-26

### Run the service as its own user, with no privilege beyond sending pings
- **Why:** inferred: it limits what a flaw in Rollcall could reach.
- **By:** Claude, 2026-12-26

### HTTPS and a login through nginx, as an option
- **Why:** the owner wanted to open the page without an SSH tunnel. Claude chose nginx because Debian's
  Caddy is old and has no built-in rate limit. It is weaker than a tunnel: the login prompt is
  reachable from the network, and a password is weaker than a key.
- **By:** Owner for the proxy, Claude for the rest, 2026-12-26

### A self-signed certificate that is not a certificate authority
- **Why:** it needs no outside service or stored DNS credential, and a computer that trusts it trusts
  this page only. The cost is trusting it once on each computer.
- **By:** Claude, 2026-12-26

### nginx proves a login to Rollcall with a shared key
- **Why:** a request that reaches Rollcall's own port directly has not passed the login, and a user name
  header alone could be forged there. Reading the page does not need the key.
- **By:** Claude, 2026-12-26

## Editing on the page

### Add, change, rename and remove devices on the page
- **Why:** the owner asked for basic editing of the inventory through the page. Claude read "basic" as
  devices and their details. Groups, types and moving a device between groups stay in the file,
  because they change what many devices inherit.
- **By:** Owner for editing, Claude for the scope, 2026-12-26

### Never edit checks or `via` on the page
- **Why:** a `command` check runs a program, and `via` picks where it runs. Whoever got hold of the
  page's password could otherwise run commands on the Rollcall machine. For the same reason a host set
  on the page can only have letters, digits and `. : _ -`, as a `command` check may pass it to a shell.
- **By:** Claude, 2026-12-26

### Off until `editing.sh on`, and only through the login
- **Why:** without a login, anyone who can reach the page could edit. Rollcall accepts an edit only with
  the key nginx adds after the login, so its own port stays read-only. It also requires that the
  request comes from its own page, because browsers send a saved login along with requests other
  websites start.
- **By:** Claude, 2026-12-26

### The YAML file stays the only source of truth
- **Why:** the owner also edits it by hand. A database or a second file would let the two disagree. A
  save is refused if the file changed since the form was opened.
- **By:** Owner for the file as the source of truth, Claude for the rest, 2026-12-26

### Replace only the changed text, with PyYAML's positions
- **Why:** writing the whole file back with PyYAML would drop every comment. A library that keeps them
  (ruamel.yaml) is one more dependency and can still reflow the file. Each result is loaded again
  and must equal the old contents plus the change, or nothing is saved.
- **By:** Claude, 2026-12-26

### Write the file in place, after copying it to a backup
- **Why:** replacing it atomically would need write access to its folder, where the service could then
  swap files that root uses. The cost is that a power cut during a save can damage the file, which is
  why the backup is written first. Why 50 backups: enough to undo a bad day, and they are small.
- **By:** Claude, 2026-12-26

### `sudo rollcall` runs as the `rollcall` user
- **Why:** the service may now be able to write the inventory, and the inventory can name commands. Run
  as root, a flaw in the service would become control of the machine.
- **By:** Claude, 2026-12-26

## Patch levels

### Ask Debian and Ubuntu machines directly
- **Why:** it gives exact pending updates and reboots instead of guesses from network traffic.
- **By:** Owner allowed direct access, Claude chose the method, 2026-12-26
  ([PR 3](https://github.com/Necron-99/rollcall/pull/3))

### One SSH key that can only print one line of status
- **Why:** the Rollcall machine's access to other machines should be as narrow as possible. The key
  belongs to an unprivileged user and works only from Rollcall's address, which must therefore be fixed.
- **By:** Claude, 2026-12-26

### Record host keys at enrollment and refuse a changed one
- **Why:** inferred: a changed key can mean a different machine is answering. When a manual run as
  root failed this check, the lookup was fixed and the check stayed on.
- **By:** Claude, 2026-12-26

### Degraded for a waiting security update, a needed reboot, or package lists over 3 days old
- **Why:** inferred: old lists can hide waiting updates. Other updates are only counted. Why 3 days:
  not recorded.
- **By:** Claude, 2026-12-26

## Repository

### Public, without any real inventory
- **Why:** the owner wanted a host's built-in security scanning and was willing to publish the code.
  An inventory describes a private network, so only the example belongs here.
- **By:** Owner, 2026-12-26

### No server names or personal information, unless it has to be public
- **Why:** nothing should be exposed that doesn't need to be. The owner's name and email
  domain are already public, so they are not treated as secret. This covers code, commits, pull
  requests and this file, so examples use made-up names and reserved addresses.
- **By:** Owner, 2026-12-26

### GitHub rather than GitLab
- **Why:** code scanning, secret scanning and push protection are free for public repositories.
  GitLab's fuller scanning needs a paid plan.
- **By:** Owner offered both, Claude chose, 2026-12-26

### Tests and CodeQL on every change and every week
- **Why:** new vulnerabilities are reported after code is written.
- **By:** Claude, 2026-12-26

### Dependabot raises a minimum version only when it has to
- **Why:** `PyYAML>=6` already allows newer versions, so those pull requests changed nothing.
- **By:** Claude, 2026-12-26

### MIT Non-AI license
- **Why:** without a license the code could be read but not legally reused. The owner chose MIT with a
  ban on AI training over plain MIT; the reason for the ban was not recorded. The cost is that it is
  not a standard open source license and may be hard to enforce.
- **Which text:** several licenses go by similar names. This is
  [NON-AI-MIT](https://github.com/non-ai-licenses/non-ai-licenses/blob/cd9380ffdb12c1749c10c47b8297ae2b18f065cd/NON-AI-MIT),
  word for word except the copyright line, because its name matches the owner's choice and it limits
  only training and datasets. [NoAiLicense](https://github.com/28pins/noailicense) also forbids giving
  the code to an AI tool as input, which would stop others from using one to work on it.
- **By:** Owner for the license, Claude for the text, 2026-12-26

## Open

Nothing at the moment.
