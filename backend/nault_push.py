#!/usr/bin/env python3

import os
import ipaddress
import hmac
import base64
import sqlite3
import logging
from pathlib import Path

import aiohttp
from aiohttp import web
from subscriptions import Store, install_routes
from confirmations import Monitor, migrate
from delivery import Delivery
from retention import Retention
from releases import migrate_releases, install_release_route

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from settings import (
    HOST, PORT, DB_PATH, PROFILE,
    PROXY_AUTH_REQUIRED,
    SUBSCRIPTIONS_ENABLED, DELIVERY_ENABLED, RPC_URL, MAINTENANCE, CONTAINER, trusted_proxy
)

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s %(message)s"
)

log = logging.getLogger("nault-push")


def open_database():
    db = sqlite3.connect(DB_PATH, timeout=5)
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA busy_timeout = 5000")
    return db


def initialize_database():
    db = open_database()
    try:
        db.execute("PRAGMA journal_mode = WAL")
        db.commit()
    finally:
        db.close()

    log.info("SQLite initialized")


def load_vapid_public_key():
    credential_dir = Path(os.environ["CREDENTIALS_DIRECTORY"])

    private_key = serialization.load_pem_private_key(
        (credential_dir / "vapid.pem").read_bytes(),
        password=None
    )

    if not isinstance(private_key, ec.EllipticCurvePrivateKey):
        raise RuntimeError("Invalid VAPID key type")

    if not isinstance(private_key.curve, ec.SECP256R1):
        raise RuntimeError("Invalid VAPID curve")

    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint
    )

    return base64.urlsafe_b64encode(
        public_key
    ).decode("ascii").rstrip("=")


async def config(request):
    return web.json_response(
        {
            "enabled": SUBSCRIPTIONS_ENABLED,
            "vapidPublicKey": request.app["vapid_public_key"],
            "notificationPresentationVersion": 1
        },
        headers={"Cache-Control": "no-store"}
    )


async def health(request):
    sqlite_ok = False
    rpc_ok = False

    try:
        db = open_database()
        try:
            sqlite_ok = db.execute(
                "SELECT 1"
            ).fetchone()[0] == 1
        finally:
            db.close()
    except sqlite3.Error:
        pass

    try:
        timeout = aiohttp.ClientTimeout(total=5)

        async with aiohttp.ClientSession(
            timeout=timeout,
            trust_env=False
        ) as session:
            async with session.post(
                RPC_URL,
                json={"action": "version"},
                allow_redirects=False
            ) as response:
                response.raise_for_status()
                result = await response.json()

                rpc_ok = (
                    result.get("network") == "live"
                    and result.get("node_vendor", "").startswith("RsNano")
                )

    except Exception:
        pass

    monitor_health = request.app["monitor"].health()
    retention = request.app["retention"]
    healthy = sqlite_ok and rpc_ok and monitor_health["rsnano_websocket"] and not monitor_health["reconciliation_degraded"] and not retention.failed

    return web.json_response(
        {
            "service": "nault-push",
            "status": "ok" if healthy else "degraded",
            "sqlite": sqlite_ok,
            "rsnano_rpc": rpc_ok,
            "vapid": True,
            "subscriptions_enabled": SUBSCRIPTIONS_ENABLED,
            "maintenance": MAINTENANCE,
            "retention_last_ok": retention.last_ok,
            "retention_failed": retention.failed,
            **monitor_health,
            **request.app["delivery"].health()
        },
        status=200 if healthy else 503,
        headers={"Cache-Control": "no-store"}
    )


@web.middleware
async def maintenance_gate(request, handler):
    if MAINTENANCE and (request.method, request.path) not in (("GET", "/healthz"), ("GET", "/api/push/config")):
        return web.json_response({"error": "maintenance"}, status=503, headers={"Cache-Control": "no-store"})
    return await handler(request)


def main():
    initialize_database()

    secret = None
    if PROXY_AUTH_REQUIRED:
        secret = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "proxy.token").read_text().strip()
        if len(secret) != 64:
            raise RuntimeError("Invalid proxy credential")
    release_secret = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "release.token").read_text().strip()
    if len(release_secret) != 64 or any(c not in '0123456789abcdef' for c in release_secret) or release_secret == secret:
        raise RuntimeError('Invalid independent release credential')
    @web.middleware
    async def proxy_gate(request, handler):
        if CONTAINER:
            peer = request.transport.get_extra_info('peername') if request.transport else None
            try:
                local = ipaddress.ip_address(peer[0]).is_loopback
            except (ValueError, TypeError, IndexError):
                local = False
            if not local and (not trusted_proxy(peer) or not request.path.startswith('/api/push/')):
                return web.json_response({'error':'forbidden'}, status=403, headers={'Cache-Control':'no-store'})
        if request.path == '/internal/releases':
            peer = request.transport.get_extra_info('peername') if request.transport else None
            supplied = request.headers.getall('X-Nault-Release-Token', [])
            if (not peer or peer[0] != '127.0.0.1' or request.method != 'POST' or
                    len(supplied) != 1 or not hmac.compare_digest(supplied[0].encode(), release_secret.encode())):
                return web.json_response({'error':'forbidden'},status=403,headers={'Cache-Control':'no-store'})
            return await handler(request)
        if request.path == "/healthz" and request.method == "GET":
            return await handler(request)
        if not PROXY_AUTH_REQUIRED:
            return await handler(request)
        supplied = request.headers.getall("X-Nault-Test-Token", [])
        if len(supplied) != 1 or not hmac.compare_digest(supplied[0].encode(), secret.encode()):
            return web.json_response({"error": "forbidden"}, status=403, headers={"Cache-Control":"no-store"})
        return await handler(request)
    app = web.Application(client_max_size=32 * 1024, middlewares=[maintenance_gate, proxy_gate])
    app["vapid_public_key"] = load_vapid_public_key()

    storage_key = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "storage.key").read_bytes()
    store = Store(DB_PATH, storage_key)
    store.initialize()
    retention = Retention(store)
    app["retention"] = retention
    if not MAINTENANCE:
        app.cleanup_ctx.append(retention.lifecycle)
    monitor = Monitor(store)
    app["monitor"] = monitor
    app.cleanup_ctx.append(monitor.lifecycle)
    delivery = Delivery(store, enabled=DELIVERY_ENABLED)
    app["delivery"] = delivery
    app.cleanup_ctx.append(delivery.lifecycle)
    install_routes(app, store, enabled=SUBSCRIPTIONS_ENABLED, initializer=monitor.enrollment_snapshot, trust_local_proxy=True)
    app.router.add_get("/api/push/config", config)
    install_release_route(app, store)
    app.router.add_get("/healthz", health)

    log.info("Starting Nault Web Push Backend (%s)", PROFILE)

    web.run_app(
        app,
        host=HOST,
        port=PORT,
        access_log=None,
        print=None
    )


if __name__ == "__main__":
    main()
