#!/bin/sh
# Lets the page edit the inventory, or stops it.
#   sudo ./editing.sh on      after install.sh and https.sh, once the login works
#   sudo ./editing.sh off
# Only requests that came through the https.sh login can edit. The page can never set checks or `via`.
set -eu

fail() { echo "$*" >&2; exit 1; }

inventory=/etc/rollcall/inventory.yaml
key=/etc/rollcall/proxy.key
conf=/etc/systemd/system/rollcall.service.d/editing.conf

[ "$(id -u)" = 0 ] || fail "run it with sudo"
case "${1-}" in
    on)
        grep -q ROLLCALL_OPTIONS /etc/systemd/system/rollcall.service 2>/dev/null ||
            fail "this version of Rollcall is not installed: run install.sh first"
        [ -s "$key" ] && [ -e /etc/nginx/sites-enabled/rollcall ] ||
            fail "there is no login yet: run https.sh first"
        code=$(curl -sk -o /dev/null -w '%{http_code}' https://127.0.0.1/ || true)
        [ "$code" = 401 ] || fail "expected the page to ask for a login, got $code; nothing was changed"
        mkdir -p "${conf%/*}"
        cat > "$conf" <<CONF
[Service]
Environment="ROLLCALL_OPTIONS=--edit-key $key"
ReadWritePaths=/etc/rollcall
CONF
        # The folder stays root's, so of what is in it the service can change this file only.
        chmod 660 "$inventory"
        ;;
    off)
        rm -f "$conf"
        chmod 640 "$inventory"
        ;;
    *) fail "usage: sudo ./editing.sh on|off" ;;
esac
systemctl daemon-reload
systemctl restart rollcall
echo "Editing on the page is $1."
[ "$1" = off ] || echo "Each save keeps the version before it in /var/lib/rollcall/backups (the last 50)."
