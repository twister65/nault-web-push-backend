"""Environment-specific configuration; no deployment credentials in source."""
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

PROFILE = os.environ.get('NAULT_PUSH_PROFILE')
if PROFILE not in ('production', 'test'):
    raise RuntimeError('Invalid or missing NAULT_PUSH_PROFILE')
SERVICE = 'nault-push' if PROFILE == 'production' else 'nault-push-test'
PORT = 7085 if PROFILE == 'production' else 7086
HOST = '127.0.0.1'
DB_PATH = f'/var/lib/{SERVICE}/subscriptions.sqlite'
RELEASE_TOKEN_PATH = Path(f'/etc/{SERVICE}/release.token')
PROXY_AUTH_REQUIRED = PROFILE == 'test'
ORIGIN = os.environ.get('NAULT_PUSH_ORIGIN', '')
parsed = urlsplit(ORIGIN)
if not re.fullmatch(r'https://[a-z0-9.-]+(?::[0-9]{1,5})?', ORIGIN) or not parsed.hostname or not parsed.port in (None, 443):
    raise RuntimeError('NAULT_PUSH_ORIGIN must be an HTTPS origin without path or query')
CONTACT = os.environ.get('NAULT_PUSH_VAPID_CONTACT', '')
if not re.fullmatch(r'mailto:[^\s@]+@[^\s@]+', CONTACT):
    raise RuntimeError('NAULT_PUSH_VAPID_CONTACT must be a mailto URI')


def node_port(name, default):
    value = os.environ.get(name, str(default))
    if not re.fullmatch(r'[0-9]{1,5}', value) or not 1 <= int(value) <= 65535:
        raise RuntimeError('Invalid node port: ' + name)
    return int(value)


RPC_URL = f'http://[::1]:{node_port("NAULT_PUSH_RPC_PORT", 7076)}'
WS_URL = f'ws://[::1]:{node_port("NAULT_PUSH_WS_PORT", 7078)}'


def enabled(name):
    value = os.environ.get(name, '0')
    if value not in ('0', '1'):
        raise RuntimeError('Invalid setting: ' + name)
    return value == '1'


MAINTENANCE = enabled('NAULT_PUSH_MAINTENANCE')
SUBSCRIPTIONS_ENABLED = enabled('NAULT_PUSH_SUBSCRIPTIONS_ENABLED') and not MAINTENANCE
DELIVERY_ENABLED = enabled('NAULT_PUSH_DELIVERY_ENABLED') and not MAINTENANCE
