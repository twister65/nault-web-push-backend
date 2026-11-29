import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock
from subscriptions import Store
from confirmations import Monitor, migrate, address, ZERO, ProtocolError
from test_subscriptions import registration, data

SRC=address(b'\x01'*32); DST=address(b'\x02'*32)
OLD='A'*64; NEW='B'*64; OTHER='C'*64

class MonitorTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name)/'db.sqlite',b'k'*32)
        self.store.initialize(); migrate(self.store); migrate(self.store); self.store.initialize()
        self.mon=Monitor(self.store)
        reg=registration(incoming=True,outgoing=True,updates=True); reg['accounts']=[SRC,DST]
        self.binding=self.store.create(reg); self.mon.refresh_watches()
    def watch(self,acct,direction):
        with closing(self.store.connect()) as db:
            import sqlite3
            db.row_factory=sqlite3.Row
            return db.execute('SELECT * FROM watch_state WHERE account=? AND direction=?',(acct,direction)).fetchone()
    def rows(self):
        with closing(self.store.connect()) as db:
            return db.execute('SELECT w.direction,o.send_hash,o.amount_raw FROM transaction_outbox o JOIN watch_state w ON w.generation=o.generation ORDER BY w.direction,o.send_hash').fetchall()
    def info(self,amount='1000',confirmed='true'):
        return {'confirmed':confirmed,'subtype':'send','block_account':SRC,'amount':amount,'height':'2','contents':{'type':'state','account':SRC,'link':('02'*32),'link_as_account':DST}}
    async def test_baseline_and_ws_dedup(self):
        async def rpc(action,**kwargs):
            if action=='account_info': return {'confirmed_frontier':OLD,'confirmed_height':'1'}
            if action=='receivable': return {'blocks':{OLD:{'source':SRC,'amount':'1000'}}}
            if action=='block_info': return self.info()
            if action=='receivable_exists': return {'exists':'1'}
            raise AssertionError(action)
        self.mon.rpc=rpc
        await self.mon.outgoing(self.watch(SRC,'outgoing')); await self.mon.incoming(self.watch(DST,'incoming'))
        self.assertEqual(self.rows(),[])
        msg={'topic':'confirmation','message':{'hash':NEW,'account':SRC,'amount':'1000','block':{'type':'state','subtype':'send','link_as_account':DST}}}
        await self.mon.on_confirmation(msg); await self.mon.on_confirmation(msg)
        self.assertEqual(self.rows(),[('incoming',NEW,'1000'),('outgoing',NEW,'1000')])
        # A replay from before registration is ignored by the baseline.
        msg['message']['hash']=OLD
        async def older(action,**kwargs):
            if action=='block_info': return {**self.info(),'height':'1'}
            return await rpc(action,**kwargs)
        self.mon.rpc=older; await self.mon.on_confirmation(msg)
        self.assertEqual(len(self.rows()),2)
    async def test_outgoing_recovery_and_cursor(self):
        self.mon.rpc=AsyncMock(return_value={'confirmed_frontier':OLD,'confirmed_height':'1'})
        await self.mon.outgoing(self.watch(SRC,'outgoing'))
        async def rpc(action,**kwargs):
            if action=='account_info': return {'confirmed_frontier':NEW,'confirmed_height':'2'}
            if action=='account_history': return {'history':[{'hash':NEW,'height':'2','confirmed':'true','type':'state','subtype':'send','amount':'1000','previous':OLD}]}
            if action=='block_info': return self.info()
            raise AssertionError(action)
        self.mon.rpc=rpc
        await self.mon.outgoing(self.watch(SRC,'outgoing')); self.assertEqual(self.watch(SRC,'outgoing')['frontier'],NEW)
        self.assertEqual(self.rows(),[('outgoing',NEW,'1000')])
        restarted=Monitor(self.store); restarted.rpc=rpc; await restarted.outgoing(self.watch(SRC,'outgoing'))
        self.assertEqual(len(self.rows()),1)
    async def test_failure_retains_cursor(self):
        self.mon.rpc=AsyncMock(return_value={'confirmed_frontier':OLD,'confirmed_height':'1'})
        await self.mon.outgoing(self.watch(SRC,'outgoing'))
        async def rpc(action,**kwargs):
            if action=='account_info': return {'confirmed_frontier':NEW,'confirmed_height':'2'}
            if action=='account_history': return {'history':[]}
            raise AssertionError(action)
        self.mon.rpc=rpc
        with self.assertRaises(ProtocolError): await self.mon.outgoing(self.watch(SRC,'outgoing'))
        self.assertEqual(self.watch(SRC,'outgoing')['frontier'],OLD); self.assertEqual(self.rows(),[])
    async def test_threshold_and_revoke(self):
        self.mon.rpc=AsyncMock(return_value={'blocks':{}})
        await self.mon.incoming(self.watch(DST,'incoming'))
        self.mon.rpc=AsyncMock(return_value={'confirmed_frontier':OLD,'confirmed_height':'1'})
        await self.mon.outgoing(self.watch(SRC,'outgoing'))
        with closing(self.store.connect()) as db,db:
            event=(NEW,SRC,DST,1,2)
            self.mon.queue(db,self.watch(DST,'incoming')['generation'],event,'incoming')
            self.mon.queue(db,self.watch(SRC,'outgoing')['generation'],event,'outgoing')
        self.assertEqual(self.rows(),[('outgoing',NEW,'1')])
        gen=self.watch(SRC,'outgoing')['generation']
        prefs=data(outgoing=True); prefs['accounts']=[SRC,DST]
        self.store.update(self.binding['id'],self.binding['managementToken'],prefs)
        self.assertEqual(self.watch(SRC,'outgoing')['generation'],gen); self.assertIsNone(self.watch(DST,'incoming'))
        self.store.update(self.binding['id'],self.binding['managementToken'],data())
        self.assertEqual(self.rows(),[]); self.assertIsNone(self.watch(SRC,'outgoing'))
    async def test_incoming_reconciliation(self):
        self.mon.rpc=AsyncMock(return_value={'blocks':{OLD:{'source':SRC,'amount':'1000'}}})
        await self.mon.incoming(self.watch(DST,'incoming'))
        async def rpc(action,**kwargs):
            if action=='receivable': return {'blocks':{OLD:{'source':SRC,'amount':'1000'},NEW:{'source':SRC,'amount':'1000'}}}
            if action=='block_info': return self.info()
            if action=='receivable_exists': return {'exists':'1'}
            raise AssertionError(action)
        self.mon.rpc=rpc
        await self.mon.incoming(self.watch(DST,'incoming')); await self.mon.incoming(self.watch(DST,'incoming'))
        self.assertEqual(self.rows(),[('incoming',NEW,'1000')])
    async def test_unconfirmed_not_queued(self):
        self.mon.rpc=AsyncMock(return_value=self.info(confirmed='false'))
        with self.assertRaises(ProtocolError): await self.mon.verify_send(NEW)
        self.assertEqual(self.rows(),[])
    async def test_paginated_restart(self):
        self.mon.rpc=AsyncMock(return_value={'confirmed_frontier':OLD,'confirmed_height':'1'})
        await self.mon.outgoing(self.watch(SRC,'outgoing'))
        hashes={i:f'{i:064X}' for i in range(2,35)}; hashes[1]=OLD
        async def rpc(action,**kw):
            if action=='account_info': return {'confirmed_frontier':hashes[34],'confirmed_height':'34'}
            if action=='account_history':
                top=next(i for i,h in hashes.items() if h==kw['head'])
                return {'history':[{'hash':hashes[i],'height':str(i),'confirmed':'true','type':'state','subtype':'change','previous':hashes[i-1]} for i in range(top,top-int(kw['count']),-1)]}
            raise AssertionError(action)
        self.mon.rpc=rpc
        await self.mon.outgoing(self.watch(SRC,'outgoing'))
        row=self.watch(SRC,'outgoing'); self.assertEqual(row['height'],1); self.assertEqual(row['scan_height'],2)
        restarted=Monitor(self.store); restarted.rpc=rpc
        await restarted.outgoing(row)
        row=self.watch(SRC,'outgoing'); self.assertEqual(row['height'],34); self.assertIsNone(row['scan_head']); self.assertEqual(self.rows(),[])
