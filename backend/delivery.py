"""Single-worker Web Push delivery. Enrollment and network delivery are separate gates."""
import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import aiohttp
from subscriptions import (
    validate_subscription, allowed_push_host, endpoint_audience
)
from notification_text import notification_text
import releases

LOG = logging.getLogger('nault-push.delivery')
from settings import CONTACT
TTL = 86400
MAX_ATTEMPTS = 10


class PublicResolver(aiohttp.ThreadedResolver):
    async def resolve(self, host, port=0, family=0):
        if not allowed_push_host(host) or port != 443:
            raise OSError('destination not allowed')
        result = await super().resolve(host, port, family)
        if not result or any(not ipaddress.ip_address(r['host']).is_global for r in result):
            raise OSError('non-public push destination')
        return result


def payload(row):
    if row['direction'] == 'release':
        return releases.payload(row)
    title, body = notification_text(row['direction'], row['amount_raw'], row['language'], row['show_amounts'])
    # Stable opaque tag. Amount is shown only with explicit consent.
    tag = hashlib.sha256((row['generation'] + row['send_hash']).encode()).hexdigest()
    return json.dumps({'notification': {'title': title, 'body': body,
        'tag': 'nault-' + tag, 'data': {'onActionClick': {'default': {
            'operation': 'focusLastFocusedOrOpen', 'url': '/accounts'}}}}}, ensure_ascii=False).encode()


class PushTransport:
    def __init__(self, pem, session):
        from py_vapid import Vapid02
        self.vapid = Vapid02.from_pem(pem)
        self.session = session

    async def send(self, subscription, message, ttl):
        from pywebpush import WebPusher
        endpoint = validate_subscription(subscription)
        encoded = WebPusher(subscription).encode(message, content_encoding='aes128gcm')['body']
        headers = self.vapid.sign({'aud': endpoint_audience(endpoint), 'sub': CONTACT, 'exp': int(time.time()) + 3600})
        headers.update({'Content-Encoding': 'aes128gcm', 'Content-Type': 'application/octet-stream',
                        'TTL': str(ttl), 'Urgency': 'high'})
        async with self.session.post(endpoint, data=encoded, headers=headers, allow_redirects=False) as response:
            retry = response.headers.get('Retry-After', '')
            # HTTP-date is also permitted. Use the numeric delay when present;
            # otherwise use the conservative default in the worker.
            if retry.isascii() and retry.isdigit() and len(retry) <= 9:
                retry = int(retry)
            else:
                retry = None
            return response.status, retry


class Delivery:
    def __init__(self, store, enabled=False):
        self.store = store
        self.enabled = enabled
        self.transport = None
        self.accepted = self.retried = self.discarded = self.expired = self.errors = 0
        self.cooldown = 0
        self.prefer_release = False

    def health(self):
        with closing(self.store.connect()) as db:
            release_counts = dict(db.execute('SELECT status,count(*) FROM release_outbox GROUP BY status'))
        return {'release_pending': release_counts.get('pending',0), 'release_delivered': release_counts.get('delivered',0),
                'release_discarded': release_counts.get('discarded',0), 'delivery_enabled': self.enabled, 'delivery_accepted': self.accepted,
                'delivery_retries': self.retried, 'delivery_discarded': self.discarded,
                'delivery_expired_subscriptions': self.expired, 'delivery_errors': self.errors}

    def next_row(self, now):
        with closing(self.store.connect()) as db:
            db.row_factory = sqlite3.Row
            release = releases.next_release(db, now)
            transaction = db.execute('''SELECT o.*, w.direction, w.subscription_id, s.subscription_ciphertext,
                 s.min_receive_raw, s.language, s.show_amounts FROM transaction_outbox o
                 JOIN watch_state w ON w.generation=o.generation JOIN subscriptions s ON s.id=w.subscription_id
                 WHERE o.status='pending' AND o.next_attempt_at<=? AND w.ready=1
                 AND ((w.direction='incoming' AND s.notify_receivable=1) OR
                      (w.direction='outgoing' AND s.notify_outgoing=1))
                 ORDER BY o.next_attempt_at,o.id LIMIT 1''', (now,)).fetchone()
            if release is not None and (transaction is None or self.prefer_release):
                self.prefer_release = False
                return release
            if transaction is not None:
                self.prefer_release = True
            return transaction

    def finish(self, row, status, next_at=0):
        if row['direction'] == 'release':
            with closing(self.store.connect()) as db, db:
                db.execute("UPDATE release_outbox SET status=?,attempts=attempts+1,next_attempt_at=? WHERE id=? AND deployment_id=? AND status='pending'",
                           (status,next_at,row['id'],row['deployment_id']))
            return
        with closing(self.store.connect()) as db, db:
            db.execute('''UPDATE transaction_outbox SET status=?, attempts=attempts+1,next_attempt_at=?
              WHERE id=? AND generation=? AND send_hash=? AND status='pending' ''',
              (status, next_at,row['id'],row['generation'],row['send_hash']))

    def revoke(self, row):
        with closing(self.store.connect()) as db, db:
            db.execute('DELETE FROM subscriptions WHERE id=? AND subscription_ciphertext=?',
                       (row['subscription_id'],row['subscription_ciphertext']))
        self.expired += 1

    def discard(self, row):
        self.finish(row, 'discarded')
        self.discarded += 1

    def retry(self, row, now, delay=None):
        delay = max(30 * 2**min(row['attempts'], 7), delay or 0)
        if row['attempts'] + 1 >= MAX_ATTEMPTS or now + delay >= row['created_at'] + TTL:
            self.discard(row)
            return
        self.finish(row, 'pending', now + delay)
        self.retried += 1

    async def once(self, now=None):
        # There is exactly one worker. No production sending while disabled.
        if not self.enabled or self.transport is None:
            return False
        now = int(time.time()) if now is None else now
        if now < self.cooldown:
            return False
        row = self.next_row(now)
        if row is None:
            return False
        if row['attempts'] >= MAX_ATTEMPTS or now >= row['created_at'] + TTL or (
            row['direction'] == 'incoming' and int(row['amount_raw']) < int(row['min_receive_raw'])):
            self.discard(row)
            return True
        try:
            encrypted = row['subscription_ciphertext']
            subscription = json.loads(self.store.cipher.decrypt(encrypted[:12], encrypted[12:], row['subscription_id'].encode()))
            validate_subscription(subscription)
            expiry = subscription['expirationTime']
            if expiry is not None and expiry <= now * 1000:
                self.revoke(row)
                return True
        except Exception:
            self.errors += 1
            self.discard(row)
            LOG.warning('Invalid encrypted push registration; delivery discarded')
            return True
        try:
            code, delay = await self.transport.send(subscription, payload(row), max(1,row['created_at']+TTL-now))
        except Exception:
            # Never log the exception itself: it can contain the secret endpoint.
            self.errors += 1
            self.retry(row, now)
            self.cooldown = now + 30
            return True
        if 200 <= code < 300:
            self.finish(row, 'delivered')
            self.accepted += 1
        elif code in (404, 410):
            self.revoke(row)
        elif code in (401, 403, 429) or 500 <= code < 600:
            self.retry(row, now, delay if code == 429 else (300 if code in (401,403) else None))
            self.cooldown = now + max(30, delay or 0, 300 if code in (401,403) else 0)
            if code in (401,403):
                LOG.warning('Push authorization rejected; verify VAPID configuration')
        else:
            # In particular never follow redirects.
            self.errors += 1
            self.discard(row)
        return True

    async def loop(self):
        while True:
            try:
                await self.once()
            except Exception:
                self.errors += 1
                LOG.error('Delivery worker failure (details suppressed)')
            await asyncio.sleep(1)

    async def lifecycle(self, app):
        if not self.enabled:
            yield
            return
        pem = (Path(os.environ['CREDENTIALS_DIRECTORY']) / 'vapid.pem').read_bytes()
        resolver = PublicResolver()
        connector = aiohttp.TCPConnector(resolver=resolver, limit=2)
        try:
            async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=15), trust_env=False) as session:
                self.transport = PushTransport(pem, session)
                task = asyncio.create_task(self.loop())
                try:
                    yield
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    self.transport = None
        finally:
            await resolver.close()
