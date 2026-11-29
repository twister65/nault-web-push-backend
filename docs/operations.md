# Operations

## Configure and activate

`/etc/nault-push/backend.env` is root-only. Adjust the origin, VAPID contact, loopback node ports and quotas as necessary. The systemd service reads keys using LoadCredential. Production uses port 7085; a separate test profile uses port 7086, a separate user, DB and keys, and requires `X-Nault-Test-Token` injected by a trusted server-side proxy. Never put this token in browser code. A test proxy must overwrite `X-Nault-Client-IP` from a trusted client address; if that cannot be guaranteed, do not enable registration. The sample Apache rules cover production only; remote Vercel staging proxy setup is deployment-specific.

Copy/adapt the Apache snippet inside the HTTPS vhost. Check `apache2ctl configtest` before reloading. Ensure `/api/push/config` works on the PWA origin and `/healthz` and `/internal/releases` are inaccessible externally. Ensure the backend and native RPC/WS ports are not publicly reachable. Preserve the existing PWA, RPC and PoW routes. Review Apache/ModSecurity audit logging and conditional access-log exclusions; do not log API authorization, account lists, endpoint IDs or request bodies. The sample firewall rules are intentionally not an automated firewall replacement.

When health is OK, first enable `NAULT_PUSH_SUBSCRIPTIONS_ENABLED=1` in the environment file and restart the service. Test enrollment and deletion with controlled clients. Then enable `NAULT_PUSH_DELIVERY_ENABLED=1`, restart and test actual notifications. Use `sudo journalctl -u nault-push -n 100 --no-pager` for redacted service logs. HTTP 2xx from a push provider means acceptance, not display on a device.

## Maintenance and upgrade

The installer is fresh-install only. For an upgrade, take a verified backup, run CI and test migrations against an isolated copy of the database and keys. Stop the service, stage reviewed code and a new virtual environment at its final path, preserve the environment and credentials, start the service and check health. Do not run two workers against one database. If a migration changes the database, rollback code and the matching DB backup together. A restored old DB may contain revoked subscriptions or stale queues; keep delivery disabled while assessing and reconciling this risk. Automated in-place upgrades and rollback are not provided by this candidate.

## Backup and restore

Create a private backup destination: `sudo install -d -m 0700 /root/nault-backups`. Run `sudo bash scripts/backup.sh production /root/nault-backups`. This stops the service for a consistent backup and restarts it if it was active. The archive includes credentials, DB, configuration, unit and source. It is NOT encrypted; store it encrypted at rest/off-site and restrict access. The checksum detects corruption, not malicious changes.

Restore only on an isolated clean system of the same profile, using a trusted archive and matching code/dependencies. Verify the checksum, inspect the archive paths, and create the service account using the installer or equivalent manual setup. Stop the service and preserve the current installation if any. Extract into a private staging directory first; do not blindly extract into `/`. Restore the matching source, service unit, configuration and DB into their original paths, with root-owned mode 0700 config directory and 0600 secrets, and service-owned mode 0700 state directory and 0600 DB. Ensure DB ownership matches the local service UID/GID rather than the archive numeric UID. Preserve all relevant SQLite files from the stopped snapshot, run `sqlite3 /var/lib/nault-push/subscriptions.sqlite 'PRAGMA integrity_check;'`, and disable delivery and registration before startup. Restore the matching venv by reinstalling the pinned requirements. Run `systemctl daemon-reload`, start and check health. Never expose a clone of a production database or enable its delivery on the VM. Validate actual restoration using synthetic test data and keys only. Restore is manual pending VM validation.

## VM acceptance

1. Fresh Debian 13 install with a separate origin and keys, local RsNano, and Apache.
2. All 39 original tests plus CI; schema v4 and restart integrity.
3. Verify public config, strict origin, trusted client headers, quotas, internal routes blocked, disabled defaults.
4. Controlled incoming/outgoing/update-only enrollment and release baseline. Verify restart, disconnect/reconciliation, opt-out and deletion.
5. Verify backup/restore with synthetic subscriptions and matching keys; test installer refusal on rerun (no changes to secrets or state).
6. Run controlled real-browser tests; record platform limitations. Only then consider v1.0.0.
