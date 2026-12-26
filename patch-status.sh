#!/bin/sh
# Lets Rollcall ask Debian and Ubuntu machines whether they are patched, and nothing else.
#
#   ./patch-status.sh enroll [user@]host...   on the Rollcall machine, as your normal user
#
# It makes one SSH key for Rollcall and runs the `install` step on each host with your login.
# There the key belongs to an unprivileged user, works only from the Rollcall machine's address,
# and can only print one line of status. Undo it on a host with: sudo patch-status uninstall
set -eu
export LC_ALL=C

name=patch-status
program=/usr/local/bin/$name
home=/var/lib/$name             # the key, owned by root so the user cannot change it
state=/var/lib/$name-state      # the last result, written by the timer
units=/etc/systemd/system
key=/var/lib/rollcall/.ssh/$name

die() { echo "$*" >&2; exit 2; }
need_root() { [ "$(id -u)" = 0 ] || die "run it with sudo"; }

days_since() {  # the newest of the files given; prints nothing if none exists
    newest=$(stat -c %Y "$@" 2>/dev/null | sort -n | tail -1)
    [ -z "$newest" ] || echo $((($(date +%s) - newest) / 86400))
}

# What needs attention, as one line. Starts with "ok" when nothing does.
report() {
    updates=$(apt-get -s -o Debug::NoLocking=true dist-upgrade) || { echo "apt cannot list updates"; return; }
    all=$(echo "$updates" | grep -c '^Inst ' || :)
    security=$(echo "$updates" | grep '^Inst ' | grep -ci -e '-security' || :)
    age=$(days_since /var/lib/apt/periodic/update-stamp /var/lib/apt/periodic/update-success-stamp)

    problems=
    [ "$security" = 0 ] || problems="$security security updates waiting, "
    [ ! -e /run/reboot-required ] || problems="${problems}reboot needed, "
    if [ -z "$age" ]; then problems="${problems}no record of apt update, "
    elif [ "$age" -gt 3 ]; then problems="${problems}last apt update $age days ago, "; fi
    echo "${problems:-ok, }$((all - security)) other updates"
}

case "${1-}" in
refresh)
    report > "$state/new"
    mv "$state/new" "$state/status"
    ;;
show)
    [ -r "$state/status" ] || { echo "no status yet"; exit 1; }
    [ -n "$(find "$state/status" -mmin -120)" ] || { echo "status is stale, see $name.timer"; exit 1; }
    cat "$state/status"
    grep -q '^ok' "$state/status"
    ;;
install)
    need_root
    public=${2-} from=${3-}
    # Both end up in authorized_keys, so accept only what they should look like.
    echo "$public" | grep -Eqx 'ssh-ed25519 [A-Za-z0-9+/=]+( [A-Za-z0-9@._-]+)?' || die "not an ed25519 public key"
    echo "$from" | grep -Eqx '[0-9a-fA-F.:]+' || die "not an IP address: $from"
    command -v apt-get >/dev/null || die "this machine does not use apt"

    install -m 755 "$0" "$program"
    id "$name" >/dev/null 2>&1 || useradd --system --home-dir "$home" --shell /bin/sh "$name"
    usermod -p '*' "$name"      # no password can match
    install -d -m 755 "$home" "$home/.ssh"
    echo "restrict,from=\"$from\",command=\"$program show\" $public" > "$home/.ssh/authorized_keys"
    chmod 644 "$home/.ssh/authorized_keys"

    cat > "$units/$name.service" <<UNIT
[Unit]
Description=Record whether this machine is patched

[Service]
Type=oneshot
User=$name
StateDirectory=$name-state
ExecStart=$program refresh
Nice=10
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
PrivateNetwork=yes
UNIT
    cat > "$units/$name.timer" <<UNIT
[Unit]
Description=Record whether this machine is patched

[Timer]
OnBootSec=1min
OnUnitActiveSec=15min

[Install]
WantedBy=timers.target
UNIT
    systemctl daemon-reload
    systemctl enable -q --now "$name.timer"
    systemctl start "$name.service"
    echo "$(hostname): $(cat "$state/status")"
    ;;
uninstall)
    need_root
    systemctl disable -q --now "$name.timer" || :
    rm -f "$units/$name.service" "$units/$name.timer" "$program"
    systemctl daemon-reload
    ! id "$name" >/dev/null 2>&1 || userdel "$name"
    rm -rf "$home" "$state"
    ;;
enroll)
    shift
    [ $# -gt 0 ] || die "usage: ./patch-status.sh enroll [user@]host..."
    [ "$(id -u)" != 0 ] || die "run it as your normal user; it uses sudo where needed"
    id rollcall >/dev/null 2>&1 || die "install Rollcall on this machine first"
    sudo -u rollcall sh -c "umask 077; mkdir -p '${key%/*}'
        [ -f '$key' ] || ssh-keygen -q -t ed25519 -N '' -C rollcall -f '$key'"
    public=$(sudo cat "$key.pub")
    failed=
    for target; do
        host=${target#*@}
        echo "== $host"
        address=$(getent ahosts "$host" | awk 'NR == 1 {print $1}')
        from=$(ip route get "${address:-$host}" | sed -n 's/.* src \([^ ]*\).*/\1/p')
        # The first connection as rollcall remembers the host's key. After that a changed key is refused.
        scp -q "$0" "$target:$name.sh" &&
            ssh -t "$target" "sudo sh $name.sh install '$public' '$from'; code=\$?; rm -f $name.sh; exit \$code" &&
            { sudo -u rollcall ssh -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new \
                -o IdentitiesOnly=yes -i "$key" "$name@$host" || [ $? = 1 ]; } ||
            failed="$failed $host"
    done
    [ -z "$failed" ] || die "not set up:$failed"
    ;;
*)
    die "usage: $0 enroll|install|uninstall|refresh|show (see the top of the file)"
    ;;
esac
