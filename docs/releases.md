# Verified deployment announcements

The backend provides a local authenticated `/internal/releases` endpoint. It is never exposed via the public Apache proxy. The CLI verifies the served Angular `ngsw.json`, index and referenced entry-point scripts/styles, then computes a stable hash-table fingerprint. This verifies selected served assets, not the identity of the supplied Git revision or every asset; the deployment script must independently verify version/revision and success. The manifest is rechecked to detect concurrent deployment changes.

Run as root (reads the root-only deployment token), using the service's environment and venv:

```sh
sudo bash -c 'set -a; . /etc/nault-push/backend.env; set +a; exec /opt/nault-web-push-backend/nault-push/venv/bin/python /opt/nault-web-push-backend/nault-push/backend/announce_release.py verify'
```

After independently verifying the deployed version and revision, run the same command with `baseline --fingerprint <64-hex> --version <version> --revision <40-hex>` instead of `verify` for the initial deployment. This records the starting build without broadcasting. For subsequent successful deployments run `announce` with the verified values. Known fingerprints are idempotent, including rollback to a previously recorded build; never call the announcement hook after an unsuccessful deployment or an unverified rollback. The first event must be a baseline. An announcement error must be reported separately from PWA deployment failure. The deploy script should call this CLI only after successful origin verification, never on a tag/CI event alone. Automatic integration with a particular deployment script is an operator task, not a generic GitHub Actions broadcast. Do not print the token.
