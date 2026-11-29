import base64
import json
import time
import unittest
from unittest.mock import AsyncMock, MagicMock
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from delivery import PushTransport
import http_ece

class TransportTest(unittest.IsolatedAsyncioTestCase):
    async def test_encrypted_request_no_redirect(self):
        def b64(b): return base64.urlsafe_b64encode(b).decode().rstrip('=')
        receiver=ec.generate_private_key(ec.SECP256R1())
        auth=b'a'*16
        sub={'endpoint':'https://fcm.googleapis.com/wp/test-only','expirationTime':None,'keys':{'auth':b64(auth),'p256dh':b64(receiver.public_key().public_bytes(serialization.Encoding.X962,serialization.PublicFormat.UncompressedPoint))}}
        pem=ec.generate_private_key(ec.SECP256R1()).private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())
        session=MagicMock(); response=MagicMock(status=429,headers={'Retry-After':'120'})
        session.post.return_value.__aenter__=AsyncMock(return_value=response)
        session.post.return_value.__aexit__=AsyncMock(return_value=False)
        transport=PushTransport(pem,session)
        message=b'{"notification":{"title":"Test"}}'
        self.assertEqual(await transport.send(sub,message,300),(429,120))
        args,kwargs=session.post.call_args
        self.assertEqual(args,(sub['endpoint'],)); self.assertFalse(kwargs['allow_redirects'])
        self.assertEqual(kwargs['headers']['TTL'],'300')
        self.assertEqual(http_ece.decrypt(kwargs['data'],private_key=receiver,auth_secret=auth,version='aes128gcm'),message)
        self.assertTrue(kwargs['headers']['Authorization'].lower().startswith('vapid '))
        with self.assertRaises(ValueError): await transport.send({**sub,'endpoint':'https://localhost/'},message,300)
        session.post.assert_called_once()
