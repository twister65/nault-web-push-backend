#!/usr/bin/env bash
# Fresh installation only. Never replace an existing production backend.
set -euo pipefail
umask 077
[[ $EUID -eq 0 ]] || { echo 'Run with sudo' >&2; exit 1; }
[[ $# -eq 3 ]] || { echo "Usage: $0 production|test https://wallet.example.org mailto:operator@example.org" >&2; exit 1; }
profile=$1 origin=$2 contact=$3
case "$profile" in production) service=nault-push; port=7085;; test) service=nault-push-test; port=7086;; *) exit 1;; esac
[[ $origin =~ ^https://[a-z0-9.-]+(:443)?$ && $contact =~ ^mailto:[a-zA-Z0-9._+%-]+@[a-zA-Z0-9.-]+$ ]] || { echo 'Invalid origin/contact' >&2; exit 1; }
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
install -d -m 0700 /run/lock/nault-web-push-backend
exec 9>"/run/lock/nault-web-push-backend/$service.lock"
flock -n 9 || { echo "Another maintenance operation is running" >&2; exit 1; }
app=/opt/nault-web-push-backend/$service
cfg=/etc/$service
state=/var/lib/$service
unit=/etc/systemd/system/$service.service
# Do not collide with a manually managed deployment, even if stopped.
if [[ -e $cfg || -e $state || -e $app || -e $unit ]] || systemctl cat "$service.service" >/dev/null 2>&1 || getent passwd "$service" >/dev/null; then
  echo 'Existing or partial installation detected; refusing to overwrite. See docs/operations.md.' >&2; exit 1
fi
if ss -H -ltn "sport = :$port" | grep -q .; then echo 'Port already in use' >&2; exit 1; fi
. /etc/os-release
case "$ID" in debian|ubuntu) ;; *) echo 'Unsupported OS'; exit 1;; esac
apt-get update
apt-get install -y python3 python3-venv ca-certificates openssl sqlite3
# Stage dependencies and run all tests before creating service or secrets.
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
python3 -m venv "$stage/venv"
"$stage/venv/bin/python" -m pip install -r "$root/requirements.txt"
"$stage/venv/bin/python" -m pip check
NAULT_PUSH_PROFILE=$profile NAULT_PUSH_ORIGIN=$origin NAULT_PUSH_VAPID_CONTACT=$contact PYTHONPATH="$root/backend:$root/tests" "$stage/venv/bin/python" -m unittest discover -s "$root/tests" -v
useradd --system --user-group --home-dir "$state" --shell /usr/sbin/nologin "$service"
install -d -m 0755 /opt/nault-web-push-backend "$app" "$app/backend"
install -m 0644 "$root/backend/"*.py "$app/backend/"
install -m 0644 "$root/requirements.txt" "$app/requirements.txt"
# Venvs are not relocatable: create it at the final path.
python3 -m venv "$app/venv"
"$app/venv/bin/python" -m pip install -r "$root/requirements.txt"
chmod -R go-w "$app"
chmod -R a+rX "$app/venv"
install -d -m 0700 "$cfg"
install -d -m 0700 -o "$service" -g "$service" "$state"
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 -out "$cfg/vapid.pem"
openssl rand -out "$cfg/storage.key" 32
openssl rand -hex 32 > "$cfg/release.token"
if [[ $profile == test ]]; then openssl rand -hex 32 > "$cfg/proxy.token"; fi
sed -e "s/^NAULT_PUSH_PROFILE=.*/NAULT_PUSH_PROFILE=$profile/" -e "s|^NAULT_PUSH_ORIGIN=.*|NAULT_PUSH_ORIGIN=$origin|" -e "s|^NAULT_PUSH_VAPID_CONTACT=.*|NAULT_PUSH_VAPID_CONTACT=$contact|" "$root/config/example.env" > "$cfg/backend.env"
# Contact is constrained below by configuration parsing; avoid systemd shell expansion.
sed "s/%i/$service/g" "$root/config/nault-push.service" > "$unit"
if [[ $profile == test ]]; then sed -i "/^LoadCredential=release.token/a LoadCredential=proxy.token:$cfg/proxy.token" "$unit"; fi
chmod 0600 "$cfg/"*
chmod 0644 "$unit"
systemctl daemon-reload
systemd-analyze verify "$unit"
systemctl enable --now "$service.service"
echo "Installed with enrollment and delivery disabled. Check curl http://127.0.0.1:$port/healthz and configure Apache manually."
