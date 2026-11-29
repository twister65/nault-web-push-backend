import base64
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization
from subscriptions import Store, install_routes, ORIGIN, valid_account

ACCOUNT='nano_1111111111111111111111111111111111111111111111111111hifc8npp'
def b64(value): return base64.urlsafe_b64encode(value).decode().rstrip('=')
def data(incoming=False,outgoing=False,updates=True):
    return dict(notifyReceivable=incoming,notifyOutgoing=outgoing,notifyUpdates=updates,accounts=[ACCOUNT] if incoming or outgoing else [],minimumReceiveRaw='1000')

def registration(**kwargs):
    key=ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(serialization.Encoding.X962,serialization.PublicFormat.UncompressedPoint)
    return {**data(**kwargs),'subscription':{'endpoint':'https://fcm.googleapis.com/fcm/send/test-only','expirationTime':None,'keys':{'p256dh':b64(key),'auth':b64(b'a'*16)}}}

class APITest(AioHTTPTestCase):
    async def get_application(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name)/'test.sqlite',b'k'*32)
        self.store.initialize()
        self.store.initialize()
        app=web.Application(client_max_size=32768)
        install_routes(app,self.store,enabled=True)
        return app
    async def test_lifecycle(self):
        h={'Origin':ORIGIN}
        reg=registration(outgoing=True)
        r=await self.client.post('/api/push/subscriptions',json=reg,headers=h)
        self.assertEqual(r.status,201)
        binding=await r.json()
        path='/api/push/subscriptions/'+binding['id']
        auth={**h,'Authorization':'Bearer '+binding['managementToken']}
        with closing(self.store.connect()) as db:
            row=db.execute('SELECT subscription_ciphertext,management_token_hash,notify_outgoing FROM subscriptions').fetchone()
            self.assertNotIn(b'fcm.googleapis.com',row[0]); self.assertNotIn(binding['managementToken'].encode(),row[1]); self.assertEqual(row[2],1)
            self.assertEqual(db.execute('SELECT account FROM subscription_accounts').fetchone()[0],ACCOUNT)
        self.assertEqual((await self.client.post('/api/push/subscriptions',json=reg,headers=h)).status,409)
        self.assertEqual((await self.client.put(path,json=data(),headers=h)).status,401)
        self.assertEqual((await self.client.put(path,json=data(),headers=auth)).status,204)
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM subscription_accounts').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT notify_outgoing,notify_updates FROM subscriptions').fetchone(),(0,1))
        self.assertEqual((await self.client.delete(path,headers=auth)).status,204)
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM subscriptions').fetchone()[0],0)
    async def test_validation(self):
        self.assertTrue(valid_account(ACCOUNT)); self.assertFalse(valid_account(ACCOUNT[:-1]+'1'))
        h={'Origin':ORIGIN}
        reg=registration()
        self.assertEqual((await self.client.post('/api/push/subscriptions',json=reg)).status,403)
        reg['subscription']['endpoint']='https://127.0.0.1/private'
        self.assertEqual((await self.client.post('/api/push/subscriptions',json=reg,headers=h)).status,400)
        reg=registration(); reg['accounts']=[ACCOUNT]
        self.assertEqual((await self.client.post('/api/push/subscriptions',json=reg,headers=h)).status,400)
        reg=registration(outgoing=True); reg['accounts']=[ACCOUNT[:-1]+'1']
        self.assertEqual((await self.client.post('/api/push/subscriptions',json=reg,headers=h)).status,400)
        reg=registration(); reg['notifyOutgoing']='false'
        self.assertEqual((await self.client.post('/api/push/subscriptions',json=reg,headers=h)).status,400)

if __name__=='__main__': unittest.main(verbosity=2)
