#!/usr/bin/env bash
# Shared helpers; only for the repository's managed installation layout.
set -euo pipefail
umask 077
die() { echo "$*" >&2; exit 1; }
init() {
    [[ $EUID == 0 ]] || die 'Run with sudo'
    case "$1" in
        production) s=nault-push; port=7085;;
        test) s=nault-push-test; port=7086;;
        *) die 'Invalid profile';;
    esac
    profile=$1
    app=/opt/nault-web-push-backend/$s
    cfg=/etc/$s
    state=/var/lib/$s
    unit=/etc/systemd/system/$s.service
    drop=/etc/systemd/system/$s.service.d
    gate=$drop/99-nault-maintenance.conf
    db=$state/subscriptions.sqlite
    install -d -m 0700 /run/lock/nault-web-push-backend
    exec 9>"/run/lock/nault-web-push-backend/$s.lock"
    flock -n 9 || die 'Another maintenance operation is running'
}
managed() {
    for p in "$app" "$app/backend" "$cfg" "$state" "$unit" "$cfg/backend.env" "$db"; do
        [[ -e $p && ! -L $p ]] || die "Not a supported managed installation: $p"
    done
    [[ $(systemctl show "$s.service" -p FragmentPath --value) == "$unit" ]] || die 'Unexpected service unit'
    [[ -z $(systemctl show "$s.service" -p DropInPaths --value) ]] || die 'Custom drop-ins or unfinished maintenance; inspect manually'
    [[ $(systemctl show "$s.service" -p User --value) == "$s" ]] || die 'Unexpected service user'
    grep -Fxq "ExecStart=$app/venv/bin/python nault_push.py" "$unit" || die 'Unexpected ExecStart'
    grep -Fxq "EnvironmentFile=$cfg/backend.env" "$unit" || die 'Unexpected EnvironmentFile'
    grep -Fxq "NAULT_PUSH_PROFILE=$profile" "$cfg/backend.env" || die 'Unexpected profile'
    ! grep -Eq '^NAULT_PUSH_MAINTENANCE=1$' "$cfg/backend.env" || die 'Already in maintenance'
}
private_dest() {
    dest=$(realpath -e -- "$1")
    [[ -d $dest && $(stat -c %u "$dest") == 0 && $(stat -c %a "$dest") == 700 ]] || die 'Destination must be root-owned mode 700'
    case "$dest/" in "$app/"*|"$cfg/"*|"$state/"*) die 'Backup must be outside installation';; esac
}
integrity() {
    [[ -f $1 && $(sqlite3 -batch -bail "$1" 'PRAGMA integrity_check;') == ok ]] || die 'SQLite integrity check failed'
}
snapshot() {
    # Service must already be stopped.
    ! systemctl is-active --quiet "$s.service" || die 'Service still active'
    integrity "$db"
    archive=$(mktemp "$dest/$s-XXXXXXXX.tar.gz")
    if ! tar -C / -czf "$archive" "etc/$s" "var/lib/$s" "etc/systemd/system/$s.service" "opt/nault-web-push-backend/$s/backend" "opt/nault-web-push-backend/$s/requirements.txt"; then
        rm -f -- "$archive"
        die 'Backup failed'
    fi
    (cd "$dest" && sha256sum "$(basename "$archive")" > "$(basename "$archive").sha256")
    echo "Protected backup: $archive"
}
enable_gate() {
    install -d -m 0755 "$drop"
    printf '[Service]\nEnvironment=NAULT_PUSH_MAINTENANCE=1\n' > "$gate"
    if [[ ${1:-0} == 1 ]]; then
        printf 'Restart=no\n' >> "$gate"
    fi
    chmod 0644 "$gate"
    systemctl daemon-reload
}
remove_gate() {
    rm -f -- "$gate"
    systemctl daemon-reload
}
health() {
    local expected=$1 fail_fast=${2:-0} attempt active_state
    for attempt in $(seq 1 30); do
        if [[ $fail_fast == 1 ]]; then
            active_state=$(systemctl show "$s.service" -p ActiveState --value) || return 1
            case "$active_state" in
                failed|inactive) return 1;;
            esac
        fi
        if systemctl is-active --quiet "$s.service" && python3 - "$port" "$expected" <<'PY'
import json, sys, urllib.request
try:
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            f"http://127.0.0.1:{sys.argv[1]}/healthz", timeout=7) as response:
        h = json.load(response)
    assert h["status"] == "ok" and all(h[k] is True for k in ("sqlite", "rsnano_rpc", "rsnano_websocket", "vapid"))
    assert h["maintenance"] is (sys.argv[2] == "1")
    if sys.argv[2] == "1":
        assert h["subscriptions_enabled"] is False and h["delivery_enabled"] is False
except Exception:
    sys.exit(1)
PY
        then return 0; fi
        sleep 2
    done
    return 1
}
