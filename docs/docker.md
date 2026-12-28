# Self-hosted Docker deployment (candidate)

Publishing remains disabled until the maintainer completes acceptance and explicitly enables it; see [Docker Hub release publishing](docker-publication.md). The backend image contains Python and the application only, runs as UID/GID 10001, and is separate from the Nault PWA. Existing systemd installations are unchanged. Do not migrate Debian-salon with these instructions.

## Network and origin

Browser → HTTPS reverse proxy → PWA nginx → private Web Push API. The browser always calls the PWA's own origin; only the four API operations on config/subscriptions are proxied, with no separate CORS origin. Health and authenticated release endpoints remain private; the backend has no host port. Only the exact PWA proxy bridge address can access the API remotely. nginx overwrites the dedicated client IP header and removes internal credentials.

The backend needs its own reachable, synced live RsNano node with read-only RPC and confirmation WebSocket on a protected network. Configure the node hostname/IPv4 and ports; the backend container's loopback is NOT the host's loopback. Do not expose RPC/WS publicly or use enable_control. Outbound DNS/HTTPS to push providers is necessary. For independent wallet operation, configure Nault itself to use the operator's own compatible RPC/WS and optional PoW; the backend does not proxy those routes. No Twister32 endpoint is required by this stack.

The example binds PWA HTTP to host loopback only. Terminate TLS at a trusted host reverse proxy with the exact HTTPS origin set below. Its default client IP quota will aggregate clients behind that proxy; configure nginx real-IP handling exclusively for the trusted host proxy, which must overwrite incoming forwarding headers, before enabling enrollment on a shared public deployment. Do not blindly trust X-Forwarded-For. Review logging (including host TLS proxy), privacy, security headers, cache behavior and PWA service worker on the actual origin. If the private subnet overlaps your network, change the subnet, both service addresses, proxy IP setting and nginx upstream together.

## First run

From a clean checkout, on a dedicated Linux test host (rootful Docker Compose, not an existing installation):
```sh
umask 077
mkdir -m 0700 docker/credentials
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 -out docker/credentials/vapid.pem
openssl rand -out docker/credentials/storage.key 32
openssl rand -hex 32 > docker/credentials/release.token
chmod 0600 docker/credentials/*
sudo chown -R 10001:10001 docker/credentials
```
Never regenerate these files for an existing deployment. Protect them and the SQLite volume as a unit. The read-only credentials mount is accessible only to the backend UID and authorized host administrators. Use a protected operator-managed environment file outside version control:
```dotenv
NAULT_PWA_IMAGE=twister32/nault:2.0.0
NAULT_PUSH_ORIGIN=https://wallet.example.org
NAULT_PUSH_VAPID_CONTACT=mailto:operator@example.org
NAULT_PUSH_NODE_HOST=192.0.2.10
NAULT_PUSH_SUBSCRIPTIONS_ENABLED=0
NAULT_PUSH_DELIVERY_ENABLED=0
```
The PWA tag is illustrative, not published by this PR; substitute a locally built, reviewed image until publication. Replace the documentation-only node IP and example origin/contact. Configure your node firewall for the private Docker/host network only.

```sh
docker compose --env-file /path/to/private.env build web-push
docker compose --env-file /path/to/private.env up -d
docker compose --env-file /path/to/private.env ps
curl -fsS https://wallet.example.org/api/push/config
```

Check health inside the backend (HTTP 503 indicates e.g. disconnected node):
```sh
docker compose --env-file /path/to/private.env exec web-push python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:7085/healthz', timeout=8).read().decode())"
```
Check private routes cannot be reached externally. CI tests both Python profiles and synthetic proxy isolation on AMD64 and ARM64, but does not contact a real node or send notifications, nor test the real PWA image. Validate the actual PWA and node together before enabling enrollment, then delivery separately. Use separate test wallet, keys and origin. Do not expose the internal release endpoint; run the existing announcement CLI via compose exec web-push only after verified PWA deployment (see releases.md). Never trigger it merely because an image was built or pushed.

## Persistent data

Use version-pinned images and verified digests for production. Before upgrade, disable enrollment and delivery, stop the backend and take a protected offline backup of the entire named volume including SQLite WAL/SHM and all credentials. Do not run compose down -v on production; it removes the named volume. Do not use the systemd backup/upgrade scripts on Docker. Restore only matching code, database and credentials in isolation, and review revocations and queued notifications before activation. Container-specific upgrade/restore acceptance and real-device delivery remain pending.
