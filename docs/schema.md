# SQLite schema and migrations

The executable schema is defined in the Python modules. Do not run a second SQL migration mechanism. `Store.initialize()` calls the base migration, confirmation migration, release migration and retention migration in order. SQLite uses WAL, foreign keys and a 5-second busy timeout. Migrations use `BEGIN IMMEDIATE` and `PRAGMA user_version`.

| Version | Source | Changes |
| --- | --- | --- |
| 1 | backend/subscriptions.py | subscriptions, subscription_accounts, account index; encrypted subscription, keyed endpoint fingerprint and management token hash |
| 2 | backend/confirmations.py | watch_state, incoming_seen, transaction_outbox, indexes and preference-revocation trigger |
| 3 | backend/confirmations.py | language (default en), show_amounts (default false) |
| 4 | backend/releases.py | release_deployments, release_outbox, pending index, update-opt-out trigger |
| 5 | backend/retention.py | timestamps, retention indexes and minimal deduplication state |

The storage key is required to decrypt subscriptions and to retain endpoint identity. The VAPID private key must also be preserved for existing browser subscriptions. Neither key belongs in Git or the database backup alone. Foreign keys cascade on revocation. Tests cover fresh initialization, v1 migration, idempotence and integrity. Additional v2/v3 migration fixtures and live restoration tests are advisable before release.

Do not prune these records manually: the retention transaction and current-state markers preserve deduplication.

## 180-day retention (schema v5)

The new migration adds integer UTC Unix seconds `incoming_seen.seen_at`
and `transaction_outbox.send_height`, indexes, and minimal deduplication
state. It is atomic and idempotent; v1–v4 databases migrate through v4
without deleting subscriptions or live deliveries. Old seen timestamps are
recovered from their matching outbox creation time where possible. If no
reliable date exists, zero denotes unknown age; the first purge compacts
these entries instead of inventing a date or replaying notifications.

At normal service startup and every 60 seconds, one SQLite transaction
removes histories at or before the 180-day cutoff:

| Table | Action |
| --- | --- |
| incoming_seen | Compact aged or unknown-age rows into minimal current-state markers; retire those markers after confirmed complete receivable reconciliation. |
| transaction_outbox | Delete aged terminal rows; expired pending rows at the history cutoff are discarded then deleted. Preserve live deliveries. |
| release_outbox | Same expiry/deletion rule. |
| release_deployments | Delete aged metadata after its last outbox reference is removed; keep only the global fingerprint for rollback/replay protection. |

The 24-hour delivery TTL remains unchanged. The maintenance upgrade gate
does not run the periodic purge; normal activation does. The 60-second
schedule gives a cutoff-based operational maximum, subject to timer delays,
service downtime, and SQLite errors; failed purges retry and are exposed in
local health (`retention_failed`, `retention_last_ok`). It is not a guarantee
of physical erasure at the exact second.

### Deduplication is operational state, not notification history

- `incoming_current_seen` contains only the watch generation and hash
  while needed to avoid replay of an old still-receivable or unverified
  send. A successful complete confirmed receivable snapshot removes
  absent markers; RPC failures and incomplete snapshots retain them.
- `outgoing_current_seen` contains generation, hash and (where known)
  confirmed height, only as needed until the confirmed outgoing cursor
  covers it. For legacy rows with unknown height, the monitor attempts
  to verify the block via read-only RPC. Unavailable/pruned blocks can
  retain a marker until verification, cursor proof or consent revocation.
- Both watch-linked tables cascade with preference withdrawal, account
  removal and subscription deletion. They contain no amount, delivery
  status or timestamp. They can exist longer than 180 days while still
  necessary, and are pseudonymous operational data, not anonymous.
- `release_fingerprints` retains only deployment content fingerprints,
  not subscription links, dates, version, revision or delivery history.
  They are global build identifiers; retaining them prevents a rollback
  or reannouncement of an old build from notifying subscribers again.

Deleting all these markers blindly would break deduplication. The
180-day policy applies to historical records, not active consent,
necessary current-state deduplication, or global non-subscription
deployment fingerprints. These exceptions require explicit operator
review before production and corresponding disclosures; this is not a
GDPR compliance certification.

SQLite connections enable `secure_delete` and the purge requests a passive
WAL checkpoint after commit. This limits residual freed-page contents
but does not guarantee erasure of old WAL frames, file-system snapshots,
wear-levelled SSD blocks or historical backup copies.
