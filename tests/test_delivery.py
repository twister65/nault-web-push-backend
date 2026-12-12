import json
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock
from confirmations import Monitor, migrate, address
from subscriptions import Store
from test_subscriptions import registration
from delivery import Delivery, payload

class NotificationClickTest(unittest.TestCase):
    def test_transaction_notifications_focus_existing_client_or_open_accounts(self):
        for direction in ('incoming', 'outgoing'):
            with self.subTest(direction=direction):
                notification = json.loads(payload({
                    'direction': direction, 'amount_raw': '1000',
                    'language': 'fr', 'show_amounts': 0,
                    'generation': 'fixture', 'send_hash': 'A' * 64
                }))['notification']
                self.assertEqual(notification['data']['onActionClick']['default'], {
                    'operation': 'focusLastFocusedOrOpen', 'url': '/accounts'
                })


class DeliveryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name)/'db.sqlite', b'k'*32)
        self.store.initialize(); migrate(self.store)
        self.src = address(b'\x01'*32)
        reg = registration(outgoing=True); reg['accounts']=[self.src]
        self.binding = self.store.create(reg)
        Monitor(self.store).refresh_watches()
        self.now = int(time.time())
        with closing(self.store.connect()) as db, db:
            db.execute('UPDATE watch_state SET ready=1,height=1')
            db.execute("INSERT INTO transaction_outbox(generation,send_hash,amount_raw,created_at) SELECT generation,?,'1000',? FROM watch_state", ('A'*64,self.now))
        self.d = Delivery(self.store, True)
        self.d.transport = AsyncMock()
    def state(self):
        with closing(self.store.connect()) as db:
            return db.execute('SELECT status,attempts,next_attempt_at FROM transaction_outbox').fetchone()
    async def test_disabled(self):
        self.d.enabled=False; self.assertFalse(await self.d.once(self.now)); self.d.transport.send.assert_not_called()
    async def test_accept_and_no_duplicate(self):
        self.d.transport.send.return_value=(201,None)
        self.assertTrue(await self.d.once(self.now)); self.assertEqual(self.state()[:2],('delivered',1))
        self.assertFalse(await self.d.once(self.now)); self.d.transport.send.assert_awaited_once()
        args=self.d.transport.send.call_args.args
        self.assertNotIn(self.src.encode(),args[1]); self.assertNotIn(b'A'*64,args[1]); self.assertIn(b'If you did not initiate',args[1])
    async def test_retry_survives_restart(self):
        self.d.transport.send.return_value=(429,120)
        await self.d.once(self.now); self.assertEqual(self.state(),('pending',1,self.now+120))
        restarted=Delivery(self.store,True); restarted.transport=AsyncMock(); restarted.transport.send.return_value=(201,None)
        self.assertFalse(await restarted.once(self.now+119)); self.assertTrue(await restarted.once(self.now+120)); self.assertEqual(self.state()[:2],('delivered',2))
    async def test_expired_endpoint(self):
        self.d.transport.send.return_value=(410,None); await self.d.once(self.now); self.assertIsNone(self.state())
        with closing(self.store.connect()) as db: self.assertEqual(db.execute('SELECT count(*) FROM subscriptions').fetchone()[0],0)
    async def test_redirect_discarded(self):
        self.d.transport.send.return_value=(302,None); await self.d.once(self.now); self.assertEqual(self.state()[:2],('discarded',1))
    async def test_revocation(self):
        self.store.delete(self.binding['id'],self.binding['managementToken']); self.assertFalse(await self.d.once(self.now)); self.d.transport.send.assert_not_called()
    async def test_network_error(self):
        self.d.transport.send.side_effect=OSError('secret endpoint'); await self.d.once(self.now); self.assertEqual(self.state(),('pending',1,self.now+30))
    async def test_expired_queue(self):
        self.assertTrue(await self.d.once(self.now+86400)); self.assertEqual(self.state()[:2],('discarded',1)); self.d.transport.send.assert_not_called()
