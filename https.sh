#!/bin/sh
# Puts nginx in front of Rollcall: HTTPS and a login, for machines on your network.
#   sudo ./https.sh [extra-name ...]     extra DNS names the page will be opened under
# Run install.sh first, without --lan. Each run makes a new certificate, so run it again only for
# a new name or address, or before the certificate expires. The password is kept.
set -eu
cd "$(dirname "$0")"

fail() { echo "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || fail "run it with sudo"
[ ! -f /etc/systemd/system/rollcall.service.d/lan.conf ] ||
    fail "Rollcall is open to the network without a login: run install.sh without --lan first"
curl -fsS -o /dev/null http://127.0.0.1:8420/ || fail "Rollcall is not running: run install.sh first"
ss -Hltnp 'sport = :443' | grep -qv '"nginx"' &&
    fail "port 443 is already used by something other than nginx; nothing was changed"

host=$(hostname -s)
address=$(hostname -I | cut -d' ' -f1)
names="DNS:$host,DNS:$host.local,IP:$address"
for name in "$@"; do
    case "$name" in
        ""|-*|*[!A-Za-z0-9.-]*) fail "not a DNS name: $name" ;;
    esac
    names="$names,DNS:$name"
done

if ! command -v nginx >/dev/null; then
    apt-get update -q
    apt-get install -y -q nginx openssl
    rm -f /etc/nginx/sites-enabled/default      # the welcome page on port 80
fi

umask 077
if [ ! -s /etc/nginx/rollcall.htpasswd ]; then
    trap 'stty echo' EXIT
    stty -echo
    printf 'Choose a password for the user "rollcall" (12 characters or more): '; read -r password; echo
    printf 'Again: '; read -r again; echo
    stty echo
    trap - EXIT
    [ "$password" = "$again" ] || fail "the passwords differ"
    [ ${#password} -ge 12 ] || fail "too short"
    hash=$(printf '%s\n' "$password" | openssl passwd -6 -stdin)
    printf 'rollcall:%s\n' "$hash" > /etc/nginx/rollcall.htpasswd
fi
chown root:www-data /etc/nginx/rollcall.htpasswd
chmod 640 /etc/nginx/rollcall.htpasswd

# A key shared by nginx and Rollcall, so Rollcall can tell a request that passed the login.
if [ ! -s /etc/rollcall/proxy.key ]; then
    openssl rand -hex 32 > /etc/rollcall/proxy.key
fi
chown root:rollcall /etc/rollcall/proxy.key
chmod 640 /etc/rollcall/proxy.key
printf 'proxy_set_header X-Rollcall-Key %s;\n' "$(cat /etc/rollcall/proxy.key)" > /etc/nginx/rollcall-key.conf

# Self-signed and not a certificate authority: a computer that trusts it trusts this page only.
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -noenc -days 825 \
    -subj "/CN=$host" -addext "subjectAltName=$names" -addext "basicConstraints=critical,CA:FALSE" \
    -addext "keyUsage=critical,digitalSignature" -addext "extendedKeyUsage=serverAuth" \
    -keyout /etc/nginx/rollcall.key -out /etc/nginx/rollcall.crt 2>/dev/null
chmod 644 /etc/nginx/rollcall.crt

install -m 644 nginx.conf /etc/nginx/sites-available/rollcall
ln -sf ../sites-available/rollcall /etc/nginx/sites-enabled/rollcall
nginx -t -q || { rm /etc/nginx/sites-enabled/rollcall; fail "nginx refused the configuration; it was not enabled"; }
systemctl enable -q nginx
systemctl restart nginx

code=$(curl -s -o /dev/null -w '%{http_code}' --cacert /etc/nginx/rollcall.crt "https://$address/" || true)
[ "$code" = 401 ] || fail "expected the page to ask for a login, got $code: see journalctl -u nginx"

echo
echo "Rollcall is at https://$address (also https://$host.local), user rollcall. It asks for the login."
echo "Certificate to trust on your computer: /etc/nginx/rollcall.crt"
openssl x509 -in /etc/nginx/rollcall.crt -noout -enddate -fingerprint -sha256
