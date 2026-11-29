from pathlib import Path
from contextlib import closing
from unittest.mock import AsyncMock
import tempfile
from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase
from subscriptions import Store, install_routes, ORIGIN
from confirmations import Monitor, migrate, ProtocolError
from test_subscriptions import registration, data, ACCOUNT
from test_confirmations import OLD, NEW, SRC, DST

class EnrollmentTest(AioHTTPTestCase):
    async def get_application(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'db',b'k'*32); self.store.initialize(); migrate(self.store)
        self.monitor=Monitor(self.store)
        self.monitor.rpc=AsyncMock(side_effect=self.rpc)
        app=web.Application(); install_routes(app,self.store,enabled=True,initializer=self.monitor.enrollment_snapshot)
        return app
    async def rpc(self,action,**kw):
        if action=='account_info': return {'confirmed_frontier':OLD,'confirmed_height':'1'}
        if action=='receivable': return {'blocks':{OLD:{'amount':'1000','source':SRC}}}
        raise AssertionError(action)
    def rows(self):
        with closing(self.store.connect()) as db: return db.execute('SELECT account,direction,ready,frontier,height,generation FROM watch_state ORDER BY account,direction').fetchall()
    async def enroll(self,**kw):
        return await self.client.post('/api/push/subscriptions',json=registration(**kw),headers={'Origin':ORIGIN})
    async def test_ready_before_response(self):
        r=await self.enroll(incoming=True,outgoing=True); self.assertEqual(r.status,201)
        rows=self.rows(); self.assertEqual(len(rows),2); self.assertTrue(all(x[2]==1 for x in rows)); self.assertEqual(rows[1][3:5],(OLD,1))
        with closing(self.store.connect()) as db: self.assertEqual(db.execute('SELECT send_hash FROM incoming_seen').fetchall(),[(OLD,)])
    async def test_rpc_failure_atomic(self):
        self.monitor.rpc.side_effect=ProtocolError('offline')
        self.assertEqual((await self.enroll(outgoing=True)).status,503)
        self.assertEqual(self.rows(),[])
        with closing(self.store.connect()) as db: self.assertEqual(db.execute('SELECT count(*) FROM subscriptions').fetchone()[0],0)
        self.assertEqual((await self.enroll()).status,201)
    async def test_update_preserves_cursor_and_failure(self):
        r=await self.enroll(outgoing=True); self.assertEqual(r.status,201); binding=await r.json(); before=self.rows()
        h={'Origin':ORIGIN,'Authorization':'Bearer '+binding['managementToken']}; path='/api/push/subscriptions/'+binding['id']
        self.monitor.rpc.reset_mock(); self.monitor.rpc.side_effect=ProtocolError('offline')
        self.assertEqual((await self.client.put(path,json=data(outgoing=True),headers=h)).status,204); self.monitor.rpc.assert_not_called()
        self.assertEqual((await self.client.put(path,json=data(outgoing=True,incoming=True),headers=h)).status,503); self.assertEqual(self.rows(),before)
        self.monitor.rpc.side_effect=self.rpc
        self.assertEqual((await self.client.put(path,json=data(outgoing=True,incoming=True),headers=h)).status,204)
        self.assertEqual(self.rows()[1],before[0])
        self.assertEqual((await self.client.put(path,json=data(),headers=h)).status,204); self.assertEqual(self.rows(),[])
    async def test_update_only_no_rpc(self):
        self.monitor.rpc.side_effect=ProtocolError('offline')
        self.assertEqual((await self.enroll()).status,201); self.monitor.rpc.assert_not_called(); self.assertEqual(self.rows(),[])
