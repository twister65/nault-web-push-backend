#!/usr/bin/env bash
# Upgrade from a reviewed checkout; never run against the original manual deployment.
set -euo pipefail
source "$(dirname -- "$0")/common.sh"
[[ $# == 2 ]] || die "Usage: sudo $0 production|test /root/backups"
init "$1"
managed
private_dest "$2"
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
[[ -x $app/venv/bin/python ]] || die 'Missing existing Python environment'
# EnvironmentFile overrides Environment=; reject any persisted maintenance setting.
! grep -Eq '^NAULT_PUSH_MAINTENANCE=' "$cfg/backend.env" || die 'Remove explicit maintenance setting after review'
systemctl is-active --quiet "$s.service" || die 'Start and verify current service before upgrading'
# Build the venv at a permanent path. Keep the previous venv intact for rollback.
install -d -m 0755 "$app/releases"
candidate=$(mktemp -d "$app/releases/release-XXXXXXXX")
chmod 0755 "$candidate"
install -d -m 0755 "$candidate/backend"
install -m 0644 "$root/backend/"*.py "$candidate/backend/"
install -m 0644 "$root/requirements.txt" "$candidate/requirements.txt"
python3 -m venv "$candidate/venv"
"$candidate/venv/bin/python" -m pip install -r "$candidate/requirements.txt"
"$candidate/venv/bin/python" -m pip check
NAULT_PUSH_PROFILE=$profile NAULT_PUSH_ORIGIN=https://wallet.example.org NAULT_PUSH_VAPID_CONTACT=mailto:operator@example.org PYTHONPATH="$candidate/backend:$root/tests" "$candidate/venv/bin/python" -m unittest discover -s "$root/tests" -v
chmod -R a+rX,go-w "$candidate"
work=$(mktemp -d "$app/.rollback-XXXXXXXX")
phase=staging
finish() {
    local rc=$?
    trap - EXIT INT TERM
    if [[ $rc != 0 && $phase == offline ]]; then
        echo 'Upgrade failed before activation; attempting rollback' >&2
        set +e
        # Never restore state until the candidate is confirmed stopped.
        if systemctl stop "$s.service" &&
           ! systemctl is-active --quiet "$s.service"; then
            ok=1
            if [[ -e $work/backend ]]; then rm -rf -- "$app/backend" && mv "$work/backend" "$app/backend" || ok=0; fi
            if [[ -e $work/venv || -L $work/venv ]]; then rm -rf -- "$app/venv" && mv "$work/venv" "$app/venv" || ok=0; fi
            if [[ -f $work/requirements.txt ]]; then cp -p "$work/requirements.txt" "$app/requirements.txt" || ok=0; fi
            if [[ -d $work/state ]]; then
                mv "$state" "$work/failed-state" && mv "$work/state" "$state" || ok=0
            fi
            if [[ $ok == 1 ]] && remove_gate && systemctl start "$s.service"; then
                echo 'Previous code and state restored; verify health manually.' >&2
            else
                echo "Rollback incomplete; keep service offline, inspect $work and protected backup." >&2
            fi
        else
            echo 'Could not stop service safely; no state restored.' >&2
        fi
    elif [[ $rc != 0 && $phase == activated ]]; then
        echo 'Activation failed after commit point; stopping service without restoring stale state.' >&2
        systemctl stop "$s.service" || true
        echo "Investigate current state; protected backup: $archive" >&2
    fi
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
phase=offline
systemctl stop "$s.service"
snapshot
cp -a -- "$state" "$work/state.partial"
mv "$work/state.partial" "$work/state"
# Do not restart a crashing candidate while validating it.
enable_gate 1
mv "$app/backend" "$work/backend"
mv "$app/venv" "$work/venv"
cp -p "$app/requirements.txt" "$work/requirements.txt.partial"
mv "$work/requirements.txt.partial" "$work/requirements.txt"
cp -a "$candidate/backend" "$app/backend"
ln -s "$candidate/venv" "$app/venv"
cp "$candidate/requirements.txt" "$app/requirements.txt"
systemctl start "$s.service"
health 1 1 || die 'Candidate failed maintenance health check'
systemctl stop "$s.service"
integrity "$db"
# Commit point: after opening the API/transport, never restore old subscriptions automatically.
phase=activated
remove_gate
systemctl start "$s.service"
health 0 || die 'Post-activation health check failed'
phase=done
# Keep protected archive; remove redundant local database/code rollback copies.
rm -rf -- "$work"
echo "Upgrade successful. Backup retained: $archive"
