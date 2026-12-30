# Nault Web Push Backend

Self-hosted Python backend for installed Nault PWAs: incoming Nano, outgoing Nano and verified PWA release notifications. Uses SQLite, encrypted Web Push/VAPID and local read-only RsNano RPC/WebSocket. No wallet seed, private key or signing capability is required.

**Status:** initial repository candidate extracted from the tested Debian-salon production source. Managed installation, maintenance and initial Apache/firewall integration have been exercised on an isolated Debian 13 VM; see the acceptance notes and remaining checks. Apple real-device delivery remains unverified. Web Push is best-effort, not a reliable security alarm.

## Prerequisites

- Debian 13 or Ubuntu with systemd, Python 3.12/3.13 (dependency compatibility subject to CI), Apache HTTPS and a synced local RsNano live-network node.
- Local IPv6 loopback RPC 7076 and WebSocket 7078 (ports configurable); confirmations must be enabled. No RPC write access is required.
- A Nault PWA supporting the API contract in [Nault PR #92](https://github.com/twister65/Nault/pull/92).
- Outbound DNS and HTTPS to supported push services, and a valid operator email for VAPID.

## Fresh installation

Review the code and CI before running as root. On a clean VM:

```sh
sudo bash scripts/install.sh production https://wallet.example.org mailto:operator@example.org
sudo systemctl status nault-push
curl -fsS http://127.0.0.1:7085/healthz
```

Replace the example values. The installer deliberately refuses existing or partial installations; it does not overwrite secrets, migrate an existing deployment, alter Apache or apply firewall rules. It generates independent local secrets and starts the service with enrollment and delivery disabled. Configure the existing HTTPS vhost from `config/apache.conf.example`, validate the firewall and public API, then follow [operations](docs/operations.md) before enabling either gate. Do not run this installer over Debian-salon's existing service.

An optional systemd watchdog for the Apache privacy logger is documented in [Apache integration](docs/apache-integration.md#optional-apache-privacy-logger-watchdog). It is separately installed and enabled by the operator, not by the backend installer. It checks process presence, not continuous log delivery; review the supported layout and validation limits before enabling it.

## Maintenance

Managed installations support guarded upgrades and protected offline snapshots. Restore is limited to matching code and configuration; review [operations](docs/operations.md) before use. These scripts require VM acceptance testing and must not be run over the original manual Debian-salon installation.

## Development

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
export PYTHONPATH=backend:tests
export NAULT_PUSH_PROFILE=production
export NAULT_PUSH_ORIGIN=https://wallet.example.org
export NAULT_PUSH_VAPID_CONTACT=mailto:operator@example.org
.venv/bin/python -m unittest discover -s tests -v
```

The 39 inherited tests and additional maintenance/archive tests exercise subscriptions, quotas, enrollment, chain confirmations, delivery, release announcements, schema migrations and actual Web Push payload encryption (mock transport). CI runs both profiles. Dependencies are pinned to the inventory of the production installation; the clean build must confirm availability and compatibility. No live push is sent by the tests.

- [Apache, ModSecurity, logging and nftables integration](docs/apache-integration.md)
- [SQLite schema and migrations](docs/schema.md)
- [Installation, maintenance, backup and restoration](docs/operations.md)
- [Release announcements](docs/releases.md)
- [Security considerations](SECURITY.md)

## License

The original code and documentation of this project are licensed under the [MIT License](LICENSE) (SPDX: `MIT`). Third-party dependencies retain their own licenses and applicable notices.
