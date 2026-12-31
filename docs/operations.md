# Operations

## Configure and activate

For optional WAF, privacy-safe logging, firewall examples and staged rollout/rollback, follow [Apache integration](apache-integration.md). The examples are not applied by the installer.

`/etc/nault-push/backend.env` is root-only. Adjust the origin, VAPID contact, loopback node ports and quotas as necessary. The systemd service reads keys using LoadCredential. Production uses port 7085; a separate test profile uses port 7086, a separate user, DB and keys, and requires `X-Nault-Test-Token` injected by a trusted server-side proxy. Never put this token in browser code. A test proxy must overwrite `X-Nault-Client-IP` from a trusted client address; if that cannot be guaranteed, do not enable registration. The sample Apache rules cover production only; remote Vercel staging proxy setup is deployment-specific.

Copy/adapt the Apache snippet inside the HTTPS vhost. Check `apache2ctl configtest` before reloading. Ensure `/api/push/config` works on the PWA origin and `/healthz` and `/internal/releases` are inaccessible externally. Ensure the backend and native RPC/WS ports are not publicly reachable. Preserve the existing PWA, RPC and PoW routes. Review Apache/ModSecurity audit logging and conditional access-log exclusions; do not log API authorization, account lists, endpoint IDs or request bodies. The sample firewall rules are intentionally not an automated firewall replacement.

When health is OK, first enable `NAULT_PUSH_SUBSCRIPTIONS_ENABLED=1` in the environment file and restart the service. Test enrollment and deletion with controlled clients. Then enable `NAULT_PUSH_DELIVERY_ENABLED=1`, restart and test actual notifications. Use `sudo journalctl -u nault-push -n 100 --no-pager` for redacted service logs. HTTP 2xx from a push provider means acceptance, not display on a device.

## Maintenance and upgrade

Only installations created by this repository's installer are supported; do not use these scripts on the original manually managed Debian-salon backend. Custom systemd drop-ins and unfinished maintenance are rejected. Review a clean checkout, CI and dependencies before executing as root. Create a private backup directory:

```sh
sudo install -d -m 0700 /root/nault-backups
sudo bash scripts/upgrade.sh production /root/nault-backups
```

The script builds a new venv at a stable versioned path and runs all tests before downtime. It locks maintenance operations, stops the service, makes a protected snapshot, installs the candidate and starts with maintenance enabled (no external mutations or deliveries). A successful local health check is required before activation. During candidate validation only, automatic systemd restarts are disabled and a failed or inactive service triggers immediate rollback; an active candidate awaiting node connectivity retains the normal health-check retry budget. Removing the temporary gate restores the normal restart policy. Before activation failures attempt rollback of the previous code, venv and matching offline state. Once activation starts, automatic DB rollback is forbidden because clients may already have changed subscriptions or deliveries may have been accepted. A post-activation failure stops the service for investigation. Unexpected power loss or a killed process may leave recovery directories and the maintenance gate; inspect them and the backup before restarting. Configuration and credentials are not replaced by an upgrade. The script does not migrate arbitrary installations, update Apache or modify firewall rules. Retain the archive and review old versioned venvs before manually pruning unused ones.

## Backup and restore

```sh
sudo bash scripts/backup.sh production /root/nault-backups
sudo bash scripts/restore.sh production /root/nault-backups/ARCHIVE.tar.gz /root/nault-backups --confirm-restore
```

Backups contain secrets and are not encrypted: restrict access and encrypt off-site storage. Checksums detect corruption, not malicious modification. Restore is deliberately limited to an existing managed installation of the same profile, origin, code, dependencies and systemd unit. It requires the original trusted backup and checksum. The archive is extracted into private staging using a restricted regular-file/directory allowlist; the database is checked before service downtime. A pre-restore snapshot is retained. The restored service starts in maintenance mode with both enrollment and delivery disabled; if verification fails, it stays offline and recovery directories remain. Do not restore old subscriptions without reviewing revocations and stale queued notifications. Do not enable a clone of production on a test VM. Full bare-metal recovery or restoration across code versions is manual: install the exact matching version and profile on an isolated system, then restore; never silently overwrite a newer live database.

After successful restore and explicit review, stop the service, remove only the generated `/etc/systemd/system/nault-push.service.d/99-nault-maintenance.conf` (use the test unit name for test), reload systemd and start. Enrollment and delivery remain disabled in backend.env until deliberately enabled. Do not remove this gate after an interrupted upgrade without inspecting code, database and credentials first.

## VM acceptance

1. Fresh Debian 13 install with a separate origin and keys, local RsNano, and Apache.
2. All original tests and new maintenance/archive tests plus CI; schema v5 and restart integrity.
3. Verify public config, strict origin, trusted client headers, quotas, internal routes blocked, disabled defaults.
4. Controlled incoming/outgoing/update-only enrollment and release baseline. Verify restart, disconnect/reconciliation, opt-out and deletion.
5. Verify backup/restore with synthetic subscriptions and matching keys; test installer refusal on rerun. Exercise successful upgrade, failed pre-activation upgrade/rollback, post-activation failure, concurrent operation refusal and interrupted maintenance recovery.
6. Run controlled real-browser tests; record platform limitations. Only then consider v1.0.0.

## Retention acceptance and backup (Debian 13 lab)

Use the [KVM lab](https://github.com/twister65/kvm-lab) on Ubuntu-11400.
No production service, credentials, endpoint or database should be
changed or copied for this validation. Use synthetic registrations
and mock delivery; do not allow external push from a clone.

1. From the lab checkout, run `scripts/lab-status` and
   `scripts/lab-profile --check`. With Debian 13 shut down, preview
   `scripts/lab-snapshot debian13 avant-retention-v5 --description 'Before Web Push retention v5' --dry-run`.
   Confirm inventory, free space and the chosen VM before repeating with
   `--apply`. Preserve its backing chain. Work on the isolated Debian 13
   VM with the network and snapshot procedure documented in kvm-lab.
2. On Debian 13, test both profiles with the project CI command in README.
   Exercise a v4 fixture with old, recent and unknown-age records, active
   subscriptions, pending delivery, restart, duplicate incoming/outgoing
   and release events, RPC failure, consent withdrawal, and the health
   status of periodic purges. Record schema version and counts, not data.
3. Validate a consistent SQLite online backup (`Connection.backup` or
   existing Netac process), then `PRAGMA integrity_check` and
   `PRAGMA foreign_key_check` against the copy. In a private temporary
   location on Netac use synthetic DBs and an atomic replacement;
   verify the replaced file, that schema/markers/subscriptions and pending
   rows survive, and that replay still cannot enqueue duplicates.
   Do not overwrite or delete any live production backup.
4. Verify the actual Netac backup policy separately: daily replacement
   at 03:00 means the preceding backup may lag the live purge by up to
   the next successful run. Inventory any extra snapshots, archives,
   failed temporary copies and old backups; deletion/replacement is not
   physical SSD erasure. Only remove expired backups on authorization.
5. Shut down the VM, retain a validated snapshot using the same
   `lab-snapshot` command, and record results. Production (manual
   Debian-salon installations under /opt) requires a separately reviewed
   installation/rollback runbook and explicit approval. Preserve both
   databases/keys. Validate the test profile first, then production,
   then the next Netac run. Do not restore an older DB after accepting
   new deliveries or subscription changes without reconciliation.
