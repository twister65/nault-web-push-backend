#!/usr/bin/env bash
# Synthetic run only: nginx default page stands in for not-yet-published Nault.
set -euo pipefail
compose=(docker compose -p nault-smoke)
url=http://127.0.0.1:8080
curl -fsS --retry 20 --retry-all-errors --retry-delay 1 "$url/api/push/config" >/tmp/nault-config.json
python3 - <<'PY'
import json
d=json.load(open('/tmp/nault-config.json'))
assert d['enabled'] is False
assert len(d['vapidPublicKey']) == 87
PY
for path in /healthz /internal/releases /api/push/unknown; do
  test "$(curl -s -o /dev/null -w '%{http_code}' "$url$path")" = 404
done
# No node is present: full health must not claim success.
"${compose[@]}" exec -T web-push python - <<'PY'
import urllib.request, urllib.error
try:
    urllib.request.urlopen('http://127.0.0.1:7085/healthz', timeout=8)
except urllib.error.HTTPError as e:
    assert e.code == 503
else:
    raise AssertionError('unexpected healthy node')
PY
# Other containers on the egress network cannot impersonate the reverse proxy.
docker run --rm --network nault-smoke_egress --entrypoint python nault-web-push-backend:ci -c '
import urllib.request, urllib.error
req=urllib.request.Request("http://web-push:7085/api/push/config",headers={"X-Nault-Client-IP":"127.0.0.1"})
try:
    urllib.request.urlopen(req,timeout=8)
except urllib.error.HTTPError as e:
    assert e.code==403
else:
    raise AssertionError("untrusted peer accepted")
'
"${compose[@]}" exec -T web-push python -c 'import os; from pathlib import Path; assert os.getuid()==10001; assert Path("/var/lib/nault-push/subscriptions.sqlite").is_file()'
"${compose[@]}" up -d --no-deps --force-recreate web-push
curl -fsS --retry 20 --retry-all-errors --retry-delay 1 "$url/api/push/config" >/tmp/nault-config-restart.json
cmp /tmp/nault-config.json /tmp/nault-config-restart.json
