import asyncio
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

import confirmations
import releases
from delivery import TTL
from retention import RETENTION_SECONDS, Retention, purge
from subscriptions import Store
from test_subscriptions import registration

SRC=confirmations.address(b'\x01'*32)
DST=confirmations.address(b'\x02'*32)
NOW=int(time.time())
OLD=NOW-RETENTION_SECONDS
A='A'*64
B='B'*64
C='C'*64
D='D'*64


class RetentionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'db.sqlite',b'k'*32)
        self.store.initialize()
        self.monitor=confirmations.Monitor(self.store)
        reg=registration(incoming=True,outgoing=True,updates=True)
        reg['accounts']=[SRC,DST]
        self.binding=self.store.create(reg,baselines={
            (SRC,'incoming'):set(), (DST,'incoming'):set(),
            (SRC,'outgoing'):(A,1), (DST,'outgoing'):(A,1)})
        self.incoming=self.watch(DST,'incoming')['generation']
        self.outgoing=self.watch(SRC,'outgoing')['generation']

    def watch(self,acct,direction):
        with closing(self.store.connect()) as db:
            db.row_factory=sqlite3.Row
            return db.execute('SELECT * FROM watch_state WHERE account=? AND direction=?',(acct,direction)).fetchone()

    def rows(self,sql,params=()):
        with closing(self.store.connect()) as db:
            return db.execute(sql,params).fetchall()

    def event(self,digit,baseline=False):
        return {'deploymentId':digit*64,'version':'2.0.0','revision':'b'*40,'baseline':baseline}

    def queue(self,generation,h,direction,height=2):
        with closing(self.store.connect()) as db,db:
            self.monitor.queue(db,generation,(h,SRC,DST,1000,height),direction)

    def test_purge_all_histories_and_preserve_pending_and_subscriptions(self):
        self.queue(self.incoming,A,'incoming')
        self.queue(self.incoming,B,'incoming')
        self.queue(self.outgoing,C,'outgoing',2)
        releases.record(self.store,self.event('a',True))
        releases.record(self.store,self.event('c'))
        releases.record(self.store,self.event('d'))
        with closing(self.store.connect()) as db,db:
            db.execute('UPDATE incoming_seen SET seen_at=? WHERE send_hash=?',(OLD,A))
            db.execute("UPDATE transaction_outbox SET created_at=?,status='delivered' WHERE send_hash=?",(OLD,A))
            # Expired pending is not live work. A recent pending row stays pending.
            db.execute("UPDATE transaction_outbox SET created_at=? WHERE send_hash=?",(OLD,C))
            db.execute("UPDATE release_outbox SET created_at=?,status='delivered' WHERE deployment_id=?",(OLD,'c'*64))
            db.execute("UPDATE release_deployments SET deployed_at=? WHERE deployment_id!=?",(OLD,'d'*64))
        purge(self.store,NOW)
        purge(self.store,NOW)
        self.assertEqual(self.rows('SELECT send_hash FROM incoming_seen'),[(B,)])
        self.assertEqual(self.rows('SELECT send_hash,status FROM transaction_outbox'),[(B,'pending')])
        self.assertEqual(self.rows('SELECT deployment_id,status FROM release_outbox'),[('d'*64,'pending')])
        self.assertEqual(self.rows('SELECT deployment_id FROM release_deployments'),[('d'*64,)])
        self.assertEqual(self.rows('SELECT count(*) FROM subscriptions'),[(1,)])
        self.assertEqual(self.rows('SELECT count(*) FROM watch_state'),[(4,)])
        self.assertEqual(self.rows('PRAGMA foreign_key_check'),[])
        self.assertEqual(TTL,86400)
        # The release IDs still prevent replay/rollback after deletion of history.
        for event in (self.event('a',True),self.event('c')):
            self.assertTrue(releases.record(self.store,event)['duplicate'])
        # Neither an old unreceived send nor an unresolved outgoing scan is queued twice.
        self.queue(self.incoming,A,'incoming')
        self.queue(self.outgoing,C,'outgoing',2)
        self.assertEqual(self.rows('SELECT send_hash FROM transaction_outbox'),[(B,)])

    async def test_old_incoming_reconciliation_and_marker_retirement(self):
        self.queue(self.incoming,A,'incoming')
        with closing(self.store.connect()) as db,db:
            db.execute('UPDATE incoming_seen SET seen_at=?',(OLD,))
            db.execute("UPDATE transaction_outbox SET created_at=?,status='delivered'",(OLD,))
        purge(self.store,NOW)
        monitor=confirmations.Monitor(self.store)
        monitor.rpc=AsyncMock(return_value={'blocks':{A:{'source':SRC,'amount':'1000'}}})
        await monitor.incoming(self.watch(DST,'incoming'))
        self.assertEqual(self.rows('SELECT count(*) FROM transaction_outbox'),[(0,)])
        self.assertEqual(self.rows('SELECT send_hash FROM incoming_current_seen'),[(A,)])
        monitor.rpc=AsyncMock(side_effect=confirmations.ProtocolError('RPC unavailable'))
        with self.assertRaises(confirmations.ProtocolError):
            await monitor.incoming(self.watch(DST,'incoming'))
        self.assertEqual(self.rows('SELECT send_hash FROM incoming_current_seen'),[(A,)])
        monitor.rpc=AsyncMock(return_value={'blocks':{}})
        await monitor.incoming(self.watch(DST,'incoming'))
        self.assertEqual(self.rows('SELECT count(*) FROM incoming_current_seen'),[(0,)])

    async def test_outgoing_cursor_and_marker(self):
        self.queue(self.outgoing,C,'outgoing',2)
        with closing(self.store.connect()) as db,db:
            db.execute("UPDATE transaction_outbox SET created_at=?,status='delivered'",(OLD,))
        purge(self.store,NOW)
        self.assertEqual(self.rows('SELECT send_hash,height FROM outgoing_current_seen'),[(C,2)])
        self.queue(self.outgoing,C,'outgoing',2)
        self.assertEqual(self.rows('SELECT count(*) FROM transaction_outbox'),[(0,)])
        with closing(self.store.connect()) as db,db:
            db.execute('UPDATE watch_state SET height=2,frontier=? WHERE generation=?',(C,self.outgoing))
        await self.monitor.resolve_outgoing_markers(self.watch(SRC,'outgoing'))
        self.assertEqual(self.rows('SELECT count(*) FROM outgoing_current_seen'),[(0,)])
        self.queue(self.outgoing,C,'outgoing',2)
        self.assertEqual(self.rows('SELECT count(*) FROM transaction_outbox'),[(0,)])

    def test_cutoff_pending_ttl_and_revocation(self):
        self.queue(self.incoming,A,'incoming')
        self.queue(self.incoming,B,'incoming')
        self.queue(self.incoming,C,'incoming')
        with closing(self.store.connect()) as db,db:
            db.execute("UPDATE incoming_seen SET seen_at=? WHERE send_hash=?",(OLD+1,A))
            db.execute("UPDATE transaction_outbox SET created_at=?,status='delivered' WHERE send_hash=?",(OLD+1,A))
            db.execute("UPDATE transaction_outbox SET created_at=? WHERE send_hash=?",(NOW-TTL,B))
            db.execute("UPDATE incoming_seen SET seen_at=? WHERE send_hash=?",(OLD,C))
        purge(self.store,NOW)
        self.assertEqual(self.rows('SELECT send_hash,status FROM transaction_outbox ORDER BY send_hash'),
                         [(A,'delivered'),(B,'pending'),(C,'pending')])
        self.assertEqual(self.rows('SELECT send_hash FROM incoming_current_seen'),[(C,)])
        self.store.delete(self.binding['id'],self.binding['managementToken'])
        self.assertEqual(self.rows('SELECT count(*) FROM incoming_current_seen'),[(0,)])
        self.assertEqual(self.rows('SELECT count(*) FROM transaction_outbox'),[(0,)])

    async def test_startup_and_periodic_purge(self):
        retention=Retention(self.store)
        with patch('retention.INTERVAL',0.001), patch('retention.purge', wraps=purge) as mocked:
            lifecycle=retention.lifecycle(None)
            await anext(lifecycle)
            self.assertEqual(mocked.call_count,1)
            for _ in range(50):
                if mocked.call_count>1: break
                await asyncio.sleep(.002)
            self.assertGreater(mocked.call_count,1)
            self.assertIsNotNone(retention.last_ok)
            await lifecycle.aclose()


class LegacyMigrationTest(unittest.TestCase):
    def test_real_v4_schema_migrates_without_duplicate_and_backup_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'old.sqlite',b'k'*32)
            store.initialize_base()
            confirmations.migrate(store)
            releases.migrate_releases(store)
            # Build the genuine legacy schema without using new write paths.
            with closing(store.connect()) as db,db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],4)
                db.execute("""INSERT INTO subscriptions
                    (id,endpoint_fingerprint,subscription_ciphertext,management_token_hash,
                     min_receive_raw,notify_receivable,notify_outgoing,notify_updates,created_at,updated_at)
                    VALUES ('id',X'00',X'01',X'02','0',1,1,1,1,1)""")
                db.execute('INSERT INTO subscription_accounts VALUES (?,?)',('id',DST))
                db.execute("INSERT INTO watch_state(subscription_id,account,direction,generation,ready) VALUES ('id',?,'incoming','in',1)",(DST,))
                db.execute("INSERT INTO incoming_seen VALUES ('in',?)",(A,))
                db.execute("INSERT INTO incoming_seen VALUES ('in',?)",(B,))
                db.execute("INSERT INTO transaction_outbox(generation,send_hash,amount_raw,created_at,status) VALUES ('in',?,'1000',?,'delivered')",(A,OLD))
                db.execute("INSERT INTO watch_state(subscription_id,account,direction,generation,ready,frontier,height) VALUES ('id',?,'outgoing','out',1,?,1)",(DST,A))
                db.execute("INSERT INTO transaction_outbox(generation,send_hash,amount_raw,created_at,status) VALUES ('out',?,'1000',?,'delivered')",(C,OLD))
                db.execute('INSERT INTO release_deployments VALUES (?,?,?,?,?)',('a'*64,'1.0.0','b'*40,OLD,1))
            store.initialize()
            store.initialize()
            with closing(store.connect()) as db:
                self.assertEqual(db.execute('SELECT send_hash,seen_at FROM incoming_seen ORDER BY send_hash').fetchall(),[(A,OLD),(B,0)])
            purge(store,NOW)
            with closing(store.connect()) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM incoming_seen').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM incoming_current_seen').fetchone()[0],2)
                self.assertEqual(db.execute('SELECT send_hash,height FROM outgoing_current_seen').fetchall(),[(C,None)])
                with closing(sqlite3.connect(Path(tmp)/'copy.tmp')) as backup:
                    db.backup(backup)
                os.replace(Path(tmp)/'copy.tmp',Path(tmp)/'copy.sqlite')
            copy=Store(Path(tmp)/'copy.sqlite',b'k'*32)
            copy.initialize()
            with closing(copy.connect()) as db:
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchall(),[('ok',)])
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
                self.assertEqual(db.execute('SELECT count(*) FROM subscriptions').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM incoming_current_seen').fetchone()[0],2)
            result=releases.record(copy,{'deploymentId':'a'*64,'version':'1.0.0','revision':'b'*40,'baseline':True})
            self.assertTrue(result['duplicate'])
            self.assertEqual(releases.record(copy,{'deploymentId':'c'*64,'version':'2.0.0','revision':'d'*40,'baseline':False})['queued'],1)
