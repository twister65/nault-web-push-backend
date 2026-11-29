# SQLite schema and migrations

The executable schema is defined in the Python modules. Do not run a second SQL migration mechanism. `Store.initialize()` calls the base migration, confirmation migration and release migration in order. SQLite uses WAL, foreign keys and a 5-second busy timeout. Migrations use `BEGIN IMMEDIATE` and `PRAGMA user_version`.

| Version | Source | Changes |
| --- | --- | --- |
| 1 | backend/subscriptions.py | subscriptions, subscription_accounts, account index; encrypted subscription, keyed endpoint fingerprint and management token hash |
| 2 | backend/confirmations.py | watch_state, incoming_seen, transaction_outbox, indexes and preference-revocation trigger |
| 3 | backend/confirmations.py | language (default en), show_amounts (default false) |
| 4 | backend/releases.py | release_deployments, release_outbox, pending index, update-opt-out trigger |

The storage key is required to decrypt subscriptions and to retain endpoint identity. The VAPID private key must also be preserved for existing browser subscriptions. Neither key belongs in Git or the database backup alone. Foreign keys cascade on revocation. Tests cover fresh initialization, v1 migration, idempotence and integrity. Additional v2/v3 migration fixtures and live restoration tests are advisable before release.

The current implementation retains seen hashes and historical outbox/deployment records indefinitely; do not prune these arbitrarily because this can re-enable duplicate notifications. A bounded retention policy and load testing remain future work.
