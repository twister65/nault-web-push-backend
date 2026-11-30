# Apache, ModSecurity and firewall integration

This is an opt-in configuration guide, not an installer. Tested on an isolated Debian 13 VM with Apache 2.4, ModSecurity 2.9 and CRS 3.3; see the acceptance record below. Keep the existing backend, SQLite, VAPID keys, state and enrollment/delivery flags intact. Do not run managed install/upgrade/restore scripts on the original manually managed Debian-salon service.

## Reverse proxy and WAF

Back up existing vhosts, included files, ModSecurity and nftables configuration in a root-only directory. Inspect enabled modules, existing proxy ordering, logging, upstream trusted proxy settings and CRS exceptions. Keep a working console/SSH session. Use a separate test origin and dummy data first.

- Include [apache.conf.example](../config/apache.conf.example) inside the existing TLS vhost before broad proxy routes; avoid duplicate ProxyPass rules. This example only handles the production profile on 7085, not the authenticated test proxy on 7086. Preserve RPC, PoW, PWA and Vercel staging integrations. Apache overwrites the trusted client header using REMOTE_ADDR; do not trust arbitrary X-Forwarded-For. If mod_remoteip is used, restrict it to explicitly trusted upstream proxies.
- Install/enable ModSecurity and CRS per distribution instructions if absent. Adapt [modsecurity-before-crs.conf.example](../config/modsecurity-before-crs.conf.example) to the exact public hostname(s), reserve a unique rule ID and load before CRS rules (on Debian, verify security2.conf include order). It removes only rule 911100 for PUT/DELETE on subscription capability paths. Do not relax other rules or all methods globally.
- Adapt [apache-modsecurity.conf.example](../config/apache-modsecurity.conf.example) for only the exact Web Push routes. The VM used SecRuleEngine On at the dedicated vhost and scoped body limits; the route-local engine/audit settings in this portable example must be verified on the target. Remove any conflicting DetectionOnly override only after testing. Do not change global WAF/audit policy for other services. If the WAF is not available, Apache LimitRequestBody alone was insufficient for early rejection in the VM. Never treat it as equivalent protection.
- Verify config syntax, reload Apache, check HTTPS with certificate validation, config GET and internal route denial. In the VM 32767 bytes reached the disabled enrollment handler (503), and 32768/32769/65536 bytes were rejected (413), for Content-Length and chunked requests. The static root returned 200 for the same sizes after scoping; separately test actual RPC/PoW on the target. The effective observed threshold is exclusive (32767 max in these tests), not a promise that every smaller payload is accepted.
- Test ordinary real registration, update, unsubscribe and push with WAF enabled before deploying blocking policy to a live wallet. If CRS rejects valid endpoint URLs/keys, diagnose using synthetic fixtures in isolation and narrowly scope any exception. Do not expose logs or live subscriptions.

## Privacy-safe logs (dedicated vhost)

Apache's ModSecurity error messages can include URI, matched body data and identifiers even with audit logging disabled. The optional [filter](../scripts/apache-error-filter.py) uses a strict output allowlist: UTC timestamp, recognized module, severity and event only. It never writes raw message text. It runs as a privileged Apache piped logger, so install only reviewed root-owned code and use a root-owned log directory not writable by untrusted users. On Debian/Ubuntu:

```sh
sudo install -o root -g root -m 0755 scripts/apache-error-filter.py /usr/local/sbin/nault-push-error-filter.py
sudo touch /var/log/apache2/nault-push-redacted.log /var/log/apache2/nault-push-access.log
sudo chown root:adm /var/log/apache2/nault-push-redacted.log /var/log/apache2/nault-push-access.log
sudo chmod 0640 /var/log/apache2/nault-push-redacted.log /var/log/apache2/nault-push-access.log
```

Replace, do not duplicate, the vhost's ErrorLog/ErrorLogFormat/CustomLog with [apache-privacy.conf.example](../config/apache-privacy.conf.example). Ensure no inherited/global access logs, audit/debug logs, upstream proxies, journald or backend logs capture the sensitive routes. Disable audit/debug for Web Push and verify effective settings; the VM audit engine was globally Off only in the isolated test. Check logrotate uses create 640 root adm, and exercise rotation/reload. The logger reopens its target on each record, bounds line memory, rejects symlinks/nonregular or insecure files and reports output failures generically. Monitor that the logger is alive and writing; missing logs are not proof of privacy. This is vhost-wide and intentionally loses detailed diagnostics for all requests in that vhost; use a dedicated vhost or review the trade-off before applying to a shared wallet vhost. Existing raw/rotated logs are not retroactively sanitized: protect and retire them under the operator's retention policy.

Repeat synthetic tests: random 32-character subscription ID, fake authorization token and unique script marker in JSON and URL. Expect unauthorized DELETE 401 and WAF 403 for attack probes; inspect all current Apache logs, Apache/backend journals and any additional log destinations for exact markers without printing real data. Confirm new filtered events including waf_block and ensure no match. Check clean legitimate requests, malformed/oversize requests and proxy errors. Re-run after log rotation/restart.

## nftables

Use [nftables.conf.example](../config/nftables.conf.example) in the existing firewall or the optional [nftables-table.conf.example](../config/nftables-table.conf.example) as an independent table. Choose one approach, not both. Confirm the node/backend ports are intended to be private; retain public P2P (7075/7071 if applicable), SSH, HTTP/HTTPS, existing NAT and outbound DNS/HTTPS. Check the existing rules and persistence mechanism; never replace or flush a production ruleset. Validate the candidate with nft -c -f before applying. For an independent table, load once and arrange an include in the operator-managed persistent ruleset; do not reload a global file containing flush ruleset unless its full contents are reviewed. Roll back the independent table with nft delete table inet nault_push and remove its persistent include; do not delete unrelated tables.

From an external authorized test host, verify private ports 7076/7078/7085/7086 are blocked and public services still work; compare drop counters. Verify loopback health and native RPC/WS. Repeat after reboot, and for IPv6 if externally reachable. This table is defense in depth, not a complete default-deny firewall.

## Rollout and rollback

On production, stage reviewed Apache changes separately from the firewall, retain a private backup, test config before each graceful reload, and confirm public PWA, Nano/Banano RPC/WS/PoW and backend health plus notification delivery. Keep VAPID, SQLite, code, credentials and flags unchanged. For rollback, restore only the modified Apache files, configtest and reload; remove only the newly added firewall rule/table and its persistence entry, verifying existing policy remains intact. Do not re-enable raw logging for live subscriptions without understanding the exposure. Do not restart the backend just to change Apache. For Vercel or other trusted upstreams validate real client IP attribution separately.

## Acceptance record — 2026-11-30

Debian 13 VM, isolated wallet.example.org, private test CA, no real subscriptions, delivery disabled:
- TLS, public config, internal route denial, origin and method checks; CRS blocking and narrow PUT/DELETE exception.
- Standard/chunked body limits scoped to Web Push; static root unaffected.
- Five invalid requests from same source returned 400, sixth/seventh returned 429 despite forged/duplicate client IP and X-Forwarded-For; distinct loopback source returned 400. Flags restored and DB empty.
- Synthetic subscription ID, authorization token and JSON marker absent from checked Apache logs and journald after allowlist logger; CRS 403 and filtered block events retained. VM prototype used the same output allowlist; repository adds bounded input and safe file handling.
- Four private TCP ports blocked from IPv4 host; counters increased; SSH/HTTP/HTTPS reachable; persistent firewall, Apache, logger and backend active after reboot, RPC/WS healthy after reconnecting the test SSH tunnel.

Still required: CI for repository changes, exact portable configuration retest, live enrollment/update/delete and delivery with blocking WAF, log rotation/failure paths, remote IPv6 and external port tests after reboot, production-specific configuration review. No production changes were made by these VM tests.
