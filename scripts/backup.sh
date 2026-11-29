#!/usr/bin/env bash
# Offline consistent backup, contains secrets. Root-only destination.
set -euo pipefail
umask 077
[[ $EUID -eq 0 && $# -eq 2 ]] || { echo "Usage: sudo $0 production|test /root/backups" >&2; exit 1; }
case $1 in production) s=nault-push;; test) s=nault-push-test;; *) exit 1;; esac
dest=$(realpath -e -- "$2")
[[ -d $dest && $(stat -c %u "$dest") == 0 && $(stat -c %a "$dest") == 700 ]] || { echo 'Destination must be root-owned mode 700' >&2; exit 1; }
active=0
if systemctl is-active --quiet "$s.service"; then active=1; fi
trap 'if [[ $active == 1 ]]; then systemctl start "$s.service"; fi' EXIT
systemctl stop "$s.service"
db=/var/lib/$s/subscriptions.sqlite
[[ -f $db && $(sqlite3 "$db" 'PRAGMA integrity_check;') == ok ]] || { echo 'Database integrity check failed' >&2; exit 1; }
tmp=$(mktemp "$dest/$s-XXXXXXXX.tar.gz")
tar -C / -czf "$tmp" "etc/$s" "var/lib/$s" "etc/systemd/system/$s.service" "opt/nault-web-push-backend/$s/backend" "opt/nault-web-push-backend/$s/requirements.txt"
sha256sum "$tmp" > "$tmp.sha256"
echo "Protected backup: $tmp"
