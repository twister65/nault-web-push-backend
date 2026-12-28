"""Environment-specific configuration; no deployment credentials in source."""
import os
import ipaddress
import re
from pathlib import Path
from urllib.parse import urlsplit

PROFILE = os.environ.get('NAULT_PUSH_PROFILE')
if PROFILE not in ('production', 'test'):
    raise RuntimeError('Invalid or missing NAULT_PUSH_PROFILE')
SERVICE = 'nault-push' if PROFILE == 'production' else 'nault-push-test'
PORT = 7085 if PROFILE == 'production' else 7086
CONTAINER = os.environ.get('NAULT_PUSH_CONTAINER', '0')
if CONTAINER not in ('0', '1'):
    raise RuntimeError('Invalid NAULT_PUSH_CONTAINER')
CONTAINER = CONTAINER == '1'
HOST = '0.0.0.0' if CONTAINER else '127.0.0.1'
PROXY_IP = None
if CONTAINER:
    try:
        PROXY_IP = ipaddress.IPv4Address(os.environ['NAULT_PUSH_PROXY_IP'])
        if not PROXY_IP.is_private or PROXY_IP.is_loopback or PROXY_IP.is_unspecified or PROXY_IP.is_multicast or PROXY_IP.is_reserved or PROXY_IP.is_link_local:
            raise ValueError('not a private bridge address')
    except (KeyError, ValueError):
        raise RuntimeError('Container mode requires an exact private proxy IPv4 address') from None

def trusted_proxy(peer):
    try:
        addr = ipaddress.ip_address(peer[0])
        return addr.is_loopback or (CONTAINER and addr == PROXY_IP)
    except (ValueError, TypeError, IndexError):
        return False

DB_PATH = f'/var/lib/{SERVICE}/subscriptions.sqlite'
RELEASE_TOKEN_PATH = (Path(os.environ['CREDENTIALS_DIRECTORY']) if CONTAINER else Path(f'/etc/{SERVICE}')) / 'release.token'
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


NODE_HOST = '[::1]'
if CONTAINER:
    NODE_HOST = os.environ.get('NAULT_PUSH_NODE_HOST', '')
    # Hostname only: no URL, credentials, path or port.
    if not re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?', NODE_HOST):
        raise RuntimeError('Container mode requires a private RsNano hostname or IPv4 address')
RPC_URL = f'http://{NODE_HOST}:{node_port("NAULT_PUSH_RPC_PORT", 7076)}'
WS_URL = f'ws://{NODE_HOST}:{node_port("NAULT_PUSH_WS_PORT", 7078)}'


def enabled(name):
    value = os.environ.get(name, '0')
    if value not in ('0', '1'):
        raise RuntimeError('Invalid setting: ' + name)
    return value == '1'


MAINTENANCE = enabled('NAULT_PUSH_MAINTENANCE')
SUBSCRIPTIONS_ENABLED = enabled('NAULT_PUSH_SUBSCRIPTIONS_ENABLED') and not MAINTENANCE
DELIVERY_ENABLED = enabled('NAULT_PUSH_DELIVERY_ENABLED') and not MAINTENANCE
