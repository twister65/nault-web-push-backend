import os
import unittest
from unittest.mock import patch
import test_subscriptions
from test_subscriptions import registration
from subscriptions import ORIGIN, configured_int

class QuotaTest(test_subscriptions.AioHTTPTestCase):
    get_application = test_subscriptions.APITest.get_application

    async def test_capacity_and_revoke(self):
        h={'Origin':ORIGIN}
        a=registration(); b=registration()
        b['subscription']['endpoint']='https://fcm.googleapis.com/wp/test-second'
        with patch('subscriptions.MAX_SUBSCRIPTIONS',1):
            r=await self.client.post('/api/push/subscriptions',json=a,headers=h)
            self.assertEqual(r.status,201); binding=await r.json()
            self.assertEqual((await self.client.post('/api/push/subscriptions',json=b,headers=h)).status,503)
            auth={**h,'Authorization':'Bearer '+binding['managementToken']}
            self.assertEqual((await self.client.delete('/api/push/subscriptions/'+binding['id'],headers=auth)).status,204)
            self.assertEqual((await self.client.post('/api/push/subscriptions',json=b,headers=h)).status,201)

    async def test_registration_rate(self):
        h={'Origin':ORIGIN}
        a=registration(); b=registration()
        b['subscription']['endpoint']='https://fcm.googleapis.com/wp/test-second'
        with patch('subscriptions.REGISTRATIONS_PER_MINUTE',1):
            self.assertEqual((await self.client.post('/api/push/subscriptions',json=a,headers=h)).status,201)
            self.assertEqual((await self.client.post('/api/push/subscriptions',json=b,headers=h)).status,429)

    def test_config_bounds(self):
        for value in ('0','10001','-1','abc',''):
            with patch.dict(os.environ,{'TEST_QUOTA':value}):
                with self.assertRaises(ValueError): configured_int('TEST_QUOTA',200,10000)
        with patch.dict(os.environ,{'TEST_QUOTA':'10000'}):
            self.assertEqual(configured_int('TEST_QUOTA',200,10000),10000)
