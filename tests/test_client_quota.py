from pathlib import Path
import tempfile
from unittest.mock import patch, Mock
from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase
from multidict import CIMultiDict
from subscriptions import Store, install_routes, ORIGIN, client_bucket
from test_subscriptions import registration

class ClientQuotaTest(AioHTTPTestCase):
    async def get_application(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'db',b'k'*32); self.store.initialize()
        app=web.Application(); install_routes(app,self.store,enabled=True,trust_local_proxy=True)
        return app
    async def post(self,ip=None,extra=None):
        h=CIMultiDict({'Origin':ORIGIN})
        if ip is not None: h.add('X-Nault-Client-IP',ip)
        if extra: h.extend(extra)
        # A rejected payload is still a registration attempt.
        return (await self.client.post('/api/push/subscriptions',json={},headers=h)).status
    async def test_per_client_and_global(self):
        with patch('subscriptions.REGISTRATIONS_PER_CLIENT',2), patch('subscriptions.REGISTRATIONS_PER_MINUTE',3):
            self.assertEqual(await self.post('192.0.2.1'),400)
            self.assertEqual(await self.post('192.0.2.1'),400)
            self.assertEqual(await self.post('192.0.2.1',{'X-Forwarded-For':'192.0.2.9'}),429)
            self.assertEqual(await self.post('192.0.2.2'),400)
            self.assertEqual(await self.post('192.0.2.3'),429)
    async def test_missing_and_duplicate_header(self):
        self.assertEqual(await self.post(),403)
        self.assertEqual(await self.post('192.0.2.1',[('X-Nault-Client-IP','192.0.2.2')]),403)
        self.assertEqual(await self.post('invalid'),403)
    async def test_ipv6_bucket(self):
        with patch('subscriptions.REGISTRATIONS_PER_CLIENT',1):
            self.assertEqual(await self.post('2001:db8:1::1'),400)
            self.assertEqual(await self.post('2001:db8:1::2'),429)
            self.assertEqual(await self.post('2001:db8:2::1'),400)
    async def test_untrusted_peer(self):
        req=Mock(); req.transport.get_extra_info.return_value=('192.0.2.1',12345)
        req.headers=CIMultiDict({'X-Nault-Client-IP':'127.0.0.1'})
        with self.assertRaises(web.HTTPForbidden): client_bucket(req)
    async def test_window_expires(self):
        with patch('subscriptions.REGISTRATIONS_PER_CLIENT',1):
            # Patch the module's time reference, not asyncio's monotonic clock.
            with patch('subscriptions.time') as clock:
                clock.monotonic.return_value=100
                self.assertEqual(await self.post('192.0.2.1'),400)
                self.assertEqual(await self.post('192.0.2.1'),429)
                clock.monotonic.return_value=160
                self.assertEqual(await self.post('192.0.2.1'),400)
