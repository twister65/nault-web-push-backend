#!/usr/bin/env bash
# Restore trusted data and credentials into an existing matching managed installation.
set -euo pipefail
source "$(dirname -- "$0")/common.sh"
[[ $# == 4 && $4 == --confirm-restore ]] || die "Usage: sudo $0 production|test /root/backups/archive.tar.gz /root/backups --confirm-restore"
init "$1"
managed
private_dest "$3"
[[ ! -L $2 ]] || die 'Archive must not be a symlink'
input=$(realpath -e -- "$2")
[[ -f $input && $(stat -c %u "$input") == 0 && $(stat -c %a "$input") == 600 ]] || die 'Archive must be root-owned mode 600'
[[ $(stat -c %u "$(dirname "$input")") == 0 && $(stat -c %a "$(dirname "$input")") == 700 ]] || die 'Archive directory must be root-owned mode 700'
work=$(mktemp -d "$app/.restore-XXXXXXXX")
staged=$work/extracted
mkdir "$staged"
trap 'echo "Restore stopped; inspect private staging directory $work before deleting it." >&2' EXIT
python3 "$(dirname -- "$0")/restore_archive.py" "$input" "$staged" "$s"
oldcfg=$staged/etc/$s
oldstate=$staged/var/lib/$s
oldapp=$staged/opt/nault-web-push-backend/$s
cmp -s "$unit" "$staged/etc/systemd/system/$s.service" || die 'Service unit differs; restore matching version manually'
cmp -s "$app/requirements.txt" "$oldapp/requirements.txt" || die 'Dependencies differ; restore matching version manually'
diff -qr --exclude=__pycache__ "$app/backend" "$oldapp/backend" || die 'Code differs; restore matching version manually'
grep -Fxq "NAULT_PUSH_PROFILE=$profile" "$oldcfg/backend.env" || die 'Backup profile mismatch'
[[ $(grep '^NAULT_PUSH_ORIGIN=' "$oldcfg/backend.env") == "$(grep '^NAULT_PUSH_ORIGIN=' "$cfg/backend.env")" ]] || die 'Backup origin mismatch'
! grep -Eq '^NAULT_PUSH_MAINTENANCE=' "$oldcfg/backend.env" || die 'Unexpected maintenance setting in backup'
grep -q 'async def maintenance_gate' "$app/backend/nault_push.py" || die 'Installed code does not support maintenance mode'
integrity "$oldstate/subscriptions.sqlite"
# Copy to filesystem-local staging before moving the original directories.
newcfg=$(mktemp -d "/etc/.$s-restore-XXXXXXXX")
newstate=$(mktemp -d "/var/lib/.$s-restore-XXXXXXXX")
cp -a "$oldcfg/." "$newcfg/"
cp -a "$oldstate/." "$newstate/"
chown -R root:root "$newcfg"
chmod -R u=rwX,go= "$newcfg"
chown -R "$s:$s" "$newstate"
chmod -R u=rwX,go= "$newstate"
# Restored data must not enroll or send, even after removal of the maintenance gate.
sed -i -E '/^NAULT_PUSH_(SUBSCRIPTIONS|DELIVERY)_ENABLED=/d' "$newcfg/backend.env"
printf '\nNAULT_PUSH_SUBSCRIPTIONS_ENABLED=0\nNAULT_PUSH_DELIVERY_ENABLED=0\n' >> "$newcfg/backend.env"
systemctl stop "$s.service"
snapshot
enable_gate
# Keep old directories in place on their respective filesystems until verification.
cfgsave=$newcfg.previous
statesave=$newstate.previous
echo "Recovery paths: $cfgsave $statesave; pre-restore backup: $archive"
mv "$cfg" "$cfgsave"
mv "$newcfg" "$cfg"
mv "$state" "$statesave"
mv "$newstate" "$state"
systemctl start "$s.service"
if ! health 1; then
    systemctl stop "$s.service" || true
    die 'Restore health check failed; leave service offline and recover from preserved directories'
fi
trap - EXIT
rm -rf -- "$work" "$cfgsave" "$statesave"
echo "Restore verified in maintenance mode. Enrollment and delivery remain disabled."
echo "Review restored state and revoked subscriptions before removing $gate."
