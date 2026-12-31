"""Bounded notification history; compact operational deduplication state."""
import asyncio
import logging
import time
from contextlib import closing

LOG = logging.getLogger('nault-push.retention')
RETENTION_SECONDS = 180 * 86400
INTERVAL = 60


def migrate_retention(store):
    with closing(store.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == 5:
            return
        if version != 4:
            raise RuntimeError('unexpected retention schema')
        # A legacy incoming hash has no reliable age unless an outbox row exists.
        # Zero is an unknown-age sentinel: compact it at the first purge.
        db.execute('ALTER TABLE incoming_seen ADD COLUMN seen_at INTEGER NOT NULL DEFAULT 0')
        db.execute('''UPDATE incoming_seen SET seen_at=coalesce(
            (SELECT created_at FROM transaction_outbox o WHERE o.generation=incoming_seen.generation
             AND o.send_hash=incoming_seen.send_hash),0)''')
        db.execute('ALTER TABLE transaction_outbox ADD COLUMN send_height INTEGER')
        db.execute('''CREATE TABLE incoming_current_seen (
            generation TEXT NOT NULL REFERENCES watch_state(generation) ON DELETE CASCADE,
            send_hash TEXT NOT NULL, PRIMARY KEY(generation,send_hash))''')
        db.execute('''CREATE TABLE outgoing_current_seen (
            generation TEXT NOT NULL REFERENCES watch_state(generation) ON DELETE CASCADE,
            send_hash TEXT NOT NULL, height INTEGER, PRIMARY KEY(generation,send_hash))''')
        db.execute('CREATE TABLE release_fingerprints (deployment_id TEXT PRIMARY KEY NOT NULL)')
        db.execute('INSERT INTO release_fingerprints SELECT deployment_id FROM release_deployments')
        db.execute('CREATE INDEX idx_incoming_seen_at ON incoming_seen(seen_at)')
        for table in ('transaction_outbox','release_outbox'):
            db.execute(f'CREATE INDEX idx_{table}_retention ON {table}(created_at,status)')
        db.execute('CREATE INDEX idx_release_deployed_at ON release_deployments(deployed_at)')
        db.execute('CREATE INDEX idx_release_deployment_ref ON release_outbox(deployment_id)')
        db.execute('PRAGMA user_version=5')


def purge(store, now=None):
    """Atomically expire delivery and remove aged history, never active consent."""
    from delivery import TTL

    now = int(time.time()) if now is None else now
    cutoff = now - RETENTION_SECONDS
    with closing(store.connect()) as db:
        with db:
            db.execute('BEGIN IMMEDIATE')
            # Preserve the delivery worker's normal TTL lifecycle. Only expire
            # pending rows at the history cutoff if their delivery TTL is over.
            for table in ('transaction_outbox','release_outbox'):
                db.execute(f"UPDATE {table} SET status='discarded' WHERE status='pending' AND created_at<=?",
                           (min(cutoff,now-TTL),))
            db.execute('''INSERT OR IGNORE INTO incoming_current_seen
                SELECT generation,send_hash FROM incoming_seen WHERE seen_at=0 OR seen_at<=?''',(cutoff,))
            db.execute('DELETE FROM incoming_seen WHERE seen_at=0 OR seen_at<=?',(cutoff,))
            # Outgoing confirmed frontier is a durable deduplication barrier.
            # Only retain a compact marker for rows it cannot yet cover.
            db.execute("""INSERT OR IGNORE INTO outgoing_current_seen(generation,send_hash,height)
                SELECT o.generation,o.send_hash,o.send_height FROM transaction_outbox o
                JOIN watch_state w ON w.generation=o.generation
                WHERE o.created_at<=? AND o.status!='pending' AND w.direction='outgoing'
                  AND (o.send_height IS NULL OR w.height IS NULL OR o.send_height>w.height)""",(cutoff,))
            for table in ('transaction_outbox','release_outbox'):
                db.execute(f"DELETE FROM {table} WHERE created_at<=? AND status!='pending'",(cutoff,))
            # A deployment may still own a newer outbox row; avoid its cascade.
            db.execute('''DELETE FROM release_deployments WHERE deployed_at<=?
                AND NOT EXISTS (SELECT 1 FROM release_outbox WHERE deployment_id=release_deployments.deployment_id)''',(cutoff,))
        # Non-blocking checkpoint; logical deletion succeeded even with readers.
        db.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()


class Retention:
    def __init__(self, store):
        self.store = store
        self.last_ok = None
        self.failed = False

    def once(self):
        try:
            purge(self.store)
        except Exception:
            self.failed = True
            LOG.error('History retention failed (details suppressed)')
            raise
        self.failed = False
        self.last_ok = int(time.time())

    async def loop(self):
        while True:
            await asyncio.sleep(INTERVAL)
            try:
                self.once()
            except Exception:
                pass

    async def lifecycle(self, app):
        # Startup purge before accepting events; maintenance candidates are
        # migrated but intentionally not purged until actually activated.
        self.once()
        task = asyncio.create_task(self.loop())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
