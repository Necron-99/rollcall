#!/bin/sh
# Installs or updates Rollcall as a service that starts at boot. Debian, Ubuntu, Raspberry Pi OS.
#   sudo ./install.sh          page on this machine only
#   sudo ./install.sh --lan    page open to every machine on the network (there is no login)
# An existing /etc/rollcall/inventory.yaml is never overwritten.
set -eu
cd "$(dirname "$0")"

lan=
case "${1-}" in
    "") ;;
    --lan) lan=yes ;;
    *) echo "usage: sudo ./install.sh [--lan]" >&2; exit 2 ;;
esac
[ "$(id -u)" = 0 ] || { echo "run it with sudo" >&2; exit 1; }
[ -f inventory.yaml ] || [ -f /etc/rollcall/inventory.yaml ] || {
    echo "no inventory.yaml here: copy inventory.example.yaml and edit it first" >&2; exit 1; }

apt-get update -q
# Only the system's own packages, so its normal updates patch everything Rollcall uses.
apt-get install -y -q python3-yaml iputils-ping netcat-openbsd curl openssh-client

id rollcall >/dev/null 2>&1 || useradd --system --home-dir /var/lib/rollcall rollcall
rm -rf /opt/rollcall
install -d -m 755 /opt/rollcall/rollcall
install -m 644 rollcall/*.py rollcall/index.html /opt/rollcall/rollcall/
cat > /usr/local/bin/rollcall <<'EOF'
#!/bin/sh
cd /opt/rollcall || exit
# Never as root: the inventory can name commands to run, and the page may be allowed to edit it.
[ "$(id -u)" != 0 ] || exec runuser -u rollcall -- "$0" "$@"
exec /usr/bin/python3 -m rollcall -i /etc/rollcall/inventory.yaml "$@"
EOF
chmod 755 /usr/local/bin/rollcall

[ -f /etc/rollcall/inventory.yaml ] || install -D -m 644 inventory.yaml /etc/rollcall/inventory.yaml
chown root:rollcall /etc/rollcall/inventory.yaml
# editing.sh makes it writable for the service; an update keeps that.
[ -f /etc/systemd/system/rollcall.service.d/editing.conf ] && mode=660 || mode=640
chmod "$mode" /etc/rollcall/inventory.yaml
rollcall validate

install -m 644 rollcall.service /etc/systemd/system/rollcall.service
if [ "$lan" ]; then
    mkdir -p /etc/systemd/system/rollcall.service.d
    printf '[Service]\nEnvironment=ROLLCALL_HOST=0.0.0.0\n' \
        > /etc/systemd/system/rollcall.service.d/lan.conf
else
    rm -f /etc/systemd/system/rollcall.service.d/lan.conf
fi
systemctl daemon-reload
systemctl enable rollcall
systemctl restart rollcall

echo
if [ "$lan" ]; then
    echo "Rollcall is running: http://$(hostname -I | cut -d' ' -f1):8420"
else
    echo "Rollcall is running: http://127.0.0.1:8420 (add --lan to open it to the network)"
fi
echo "Inventory: /etc/rollcall/inventory.yaml   Log: journalctl -u rollcall"
