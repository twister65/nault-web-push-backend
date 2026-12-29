"""Local-only subscription API foundation. Delivery and chain reconciliation are not enabled."""
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import time
from collections import deque
from contextlib import closing
from aiohttp import web
from notification_text import LANGUAGES
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes

ALPHABET = '13456789abcdefghijkmnopqrstuwxyz'
PREFS = ('notifyReceivable', 'notifyOutgoing', 'notifyUpdates')
from settings import ORIGIN


def configured_int(name, default, maximum):
    value = os.environ.get(name, str(default))
    if not re.fullmatch(r'[0-9]{1,6}', value) or not 1 <= int(value) <= maximum:
        raise ValueError('Invalid quota configuration: ' + name)
    return int(value)


MAX_SUBSCRIPTIONS = configured_int('NAULT_PUSH_MAX_SUBSCRIPTIONS', 200, 10000)
REGISTRATIONS_PER_MINUTE = configured_int('NAULT_PUSH_REGISTRATIONS_PER_MINUTE', 20, 60)
REGISTRATIONS_PER_CLIENT = configured_int('NAULT_PUSH_REGISTRATIONS_PER_CLIENT', 5, 60)
SCHEMA = '''
CREATE TABLE subscriptions (
 id TEXT PRIMARY KEY,
 endpoint_fingerprint BLOB UNIQUE NOT NULL,
 subscription_ciphertext BLOB NOT NULL,
 management_token_hash BLOB NOT NULL,
 min_receive_raw TEXT NOT NULL,
 notify_receivable INTEGER NOT NULL CHECK(notify_receivable IN (0,1)),
 notify_outgoing INTEGER NOT NULL CHECK(notify_outgoing IN (0,1)),
 notify_updates INTEGER NOT NULL CHECK(notify_updates IN (0,1)),
 created_at INTEGER NOT NULL,
 updated_at INTEGER NOT NULL,
 CHECK(notify_receivable + notify_outgoing + notify_updates > 0)
);
CREATE TABLE subscription_accounts (
 subscription_id TEXT NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
 account TEXT NOT NULL,
 PRIMARY KEY(subscription_id, account)
);
CREATE INDEX idx_push_account ON subscription_accounts(account);
PRAGMA user_version = 1;
'''

def b32decode(value):
    result = 0
    for c in value:
        result = result * 32 + ALPHABET.index(c)
    return result


def valid_account(value):
    if not isinstance(value, str) or not re.fullmatch(r'nano_[13][' + ALPHABET + r']{59}', value):
        return False
    key = b32decode(value[5:57]).to_bytes(32, 'big')
    checksum = b32decode(value[57:]).to_bytes(5, 'big')
    return hmac.compare_digest(checksum, hashlib.blake2b(key, digest_size=5).digest()[::-1])


def decode_key(value, length):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', value):
        raise ValueError('invalid key')
    raw = base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))
    if len(raw) != length or base64.urlsafe_b64encode(raw).decode().rstrip('=') != value:
        raise ValueError('invalid key')
    return raw



def allowed_push_host(host):
    if host in (
        'fcm.googleapis.com',
        'updates.push.services.mozilla.com',
    ):
        return True

    return (
        len(host) <= 253
        and (
            host.endswith('.push.apple.com')
            or host.endswith('.notify.windows.com')
        )
        and all(
            re.fullmatch(
                r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',
                label
            )
            for label in host.split('.')
        )
    )


def endpoint_audience(endpoint):
    if not isinstance(endpoint, str) or len(endpoint) > 4096:
        raise ValueError('invalid push endpoint')

    # Microsoft WNS: HTTPS, exact path and a single opaque token.
    wns = re.fullmatch(
        r'https://([a-z0-9.-]+)/w/\?token='
        r'((?:[A-Za-z0-9_~.+/=\-]|%[0-9A-Fa-f]{2})+)',
        endpoint
    )

    if wns:
        from urllib.parse import unquote

        host, token = wns.groups()

        if (
            not host.endswith('.notify.windows.com')
            or not allowed_push_host(host)
            or not re.fullmatch(
                r'[A-Za-z0-9_~.+/=\-]+',
                unquote(token, errors='strict')
            )
        ):
            raise ValueError('invalid WNS endpoint')

        return 'https://' + host

    match = re.fullmatch(
        r'https://([a-z0-9.-]+)(/[A-Za-z0-9_:/=\-]+)',
        endpoint
    )

    if not match:
        raise ValueError('invalid push endpoint')

    host, path = match.groups()

    if not allowed_push_host(host):
        raise ValueError('unsupported push destination')

    if host.endswith('.notify.windows.com'):
        raise ValueError('invalid WNS endpoint')

    if host == 'fcm.googleapis.com':
        pattern = r'/(?:fcm/send|wp)/[A-Za-z0-9_:\-]{1,2048}'
    elif host == 'updates.push.services.mozilla.com':
        pattern = r'/wpush/v[12]/[A-Za-z0-9_-]{1,2048}={0,2}'
    else:
        pattern = r'/[A-Za-z0-9_-]{1,2048}={0,2}'

    if not re.fullmatch(pattern, path):
        raise ValueError('invalid push endpoint path')

    return 'https://' + host


def validate_subscription(sub):
    if not isinstance(sub, dict) or set(sub) != {'endpoint','expirationTime','keys'}:
        raise ValueError('invalid subscription')
    ep = sub['endpoint']
    endpoint_audience(ep)
    expiry = sub['expirationTime']
    if expiry is not None and (type(expiry) not in (int, float) or not 0 < expiry < 10**15):
        raise ValueError('invalid expiry')
    keys = sub['keys']
    if not isinstance(keys, dict) or set(keys) != {'p256dh','auth'}:
        raise ValueError('invalid keys')
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decode_key(keys['p256dh'],65))
    decode_key(keys['auth'],16)
    return ep


def validate_preferences(data, registration=False):
    expected = set(PREFS) | {'accounts','minimumReceiveRaw'} | ({'subscription'} if registration else set())
    if not isinstance(data, dict) or not expected <= set(data) <= expected | {'language','showAmounts'}:
        raise ValueError('invalid request fields')
    if 'language' in data and (not isinstance(data['language'],str) or data['language'] not in LANGUAGES):
        raise ValueError('invalid language')
    if 'showAmounts' in data and type(data['showAmounts']) is not bool:
        raise ValueError('invalid amount preference')
    flags = tuple(data[k] for k in PREFS)
    if any(type(v) is not bool for v in flags) or not any(flags):
        raise ValueError('invalid preferences')
    accounts = data['accounts']
    if not isinstance(accounts,list) or len(accounts)>64 or not all(valid_account(a) for a in accounts):
        raise ValueError('invalid accounts')
    if len(set(accounts)) != len(accounts) or bool(accounts) != (flags[0] or flags[1]):
        raise ValueError('invalid account scope')
    minimum = data['minimumReceiveRaw']
    if not isinstance(minimum,str) or not re.fullmatch(r'[0-9]{1,39}', minimum) or int(minimum) >= 2**128:
        raise ValueError('invalid minimum')
    return (*map(int, flags),str(int(minimum)),sorted(accounts))


class Store:
    def __init__(self,path,key):
        if len(key)!=32:
            raise ValueError('invalid storage key')
        self.path = str(path)
        derived = HKDF(algorithm=hashes.SHA256(),length=64,salt=None,info=b'nault-push-storage-v1').derive(key)
        self.cipher = AESGCM(derived[:32])
        self.index_key = derived[32:]

    def connect(self):
        db=sqlite3.connect(self.path,timeout=5)
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA secure_delete=ON')
        db.execute('PRAGMA busy_timeout=5000')
        return db

    def initialize_base(self):
        with closing(self.connect()) as db:
            db.execute('PRAGMA journal_mode=WAL')
            version=db.execute('PRAGMA user_version').fetchone()[0]
            if version==0:
                db.executescript('BEGIN IMMEDIATE;\n'+SCHEMA+'\nCOMMIT;')
            elif version not in (1,2,3,4,5):
                raise RuntimeError('unsupported subscription schema version')

    def initialize(self):
        from confirmations import migrate
        from releases import migrate_releases
        from retention import migrate_retention

        self.initialize_base()
        migrate(self)
        migrate_releases(self)
        migrate_retention(self)

    @staticmethod
    def scopes(data, registration=False):
        incoming,outgoing,_,_,accounts=validate_preferences(data,registration)
        return {(a,d) for a in accounts for d,enabled in (('incoming',incoming),('outgoing',outgoing)) if enabled}

    def missing_scopes(self,sid,token,data):
        wanted=self.scopes(data)
        with closing(self.connect()) as db:
            self.authorize(db,sid,token)
            current=set(db.execute('SELECT account,direction FROM watch_state WHERE subscription_id=? AND ready=1',(sid,)))
        return wanted-current

    @staticmethod
    def install_baselines(db,sid,wanted,baselines):
        if baselines is None: return  # legacy isolated tests only
        for acct,direction in sorted(wanted):
            row=db.execute('SELECT generation,ready FROM watch_state WHERE subscription_id=? AND account=? AND direction=?',(sid,acct,direction)).fetchone()
            if row and row[1]: continue
            if (acct,direction) not in baselines: raise web.HTTPServiceUnavailable()
            value=baselines[acct,direction]
            db.execute('INSERT OR IGNORE INTO watch_state(subscription_id,account,direction) VALUES (?,?,?)',(sid,acct,direction))
            gen=db.execute('SELECT generation FROM watch_state WHERE subscription_id=? AND account=? AND direction=?',(sid,acct,direction)).fetchone()[0]
            if direction=='outgoing':
                head,height=value
                db.execute('UPDATE watch_state SET ready=1,frontier=?,height=? WHERE generation=?',(head,height,gen))
            else:
                db.executemany('INSERT OR IGNORE INTO incoming_seen(generation,send_hash,seen_at) VALUES (?,?,?)',
                               [(gen,h,int(time.time())) for h in value])
                db.execute('UPDATE watch_state SET ready=1 WHERE generation=?',(gen,))

    def create(self,data,baselines=None):
        incoming,outgoing,updates,minimum,accounts=validate_preferences(data,True)
        ep=validate_subscription(data['subscription'])
        sid=secrets.token_urlsafe(24)
        token=secrets.token_urlsafe(32)
        fingerprint=hmac.digest(self.index_key,ep.encode(),'sha256')
        nonce=os.urandom(12)
        encrypted=nonce+self.cipher.encrypt(nonce,json.dumps(data['subscription'],separators=(',',':')).encode(),sid.encode())
        now=int(time.time())
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT count(*) FROM subscriptions').fetchone()[0]>=MAX_SUBSCRIPTIONS:
                raise web.HTTPServiceUnavailable()
            try:
                db.execute('''INSERT INTO subscriptions
                    (id,endpoint_fingerprint,subscription_ciphertext,management_token_hash,min_receive_raw,notify_receivable,notify_outgoing,notify_updates,created_at,updated_at,language,show_amounts)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',(sid,fingerprint,encrypted,hashlib.sha256(token.encode()).digest(),minimum,incoming,outgoing,updates,now,now,data.get('language','en'),int(data.get('showAmounts',False))))
            except sqlite3.IntegrityError:
                raise web.HTTPConflict() from None
            db.executemany('INSERT INTO subscription_accounts VALUES (?,?)',[(sid,a) for a in accounts])
            self.install_baselines(db,sid,self.scopes(data,True),baselines)
        return {'id':sid,'managementToken':token}

    def authorize(self,db,sid,token):
        row=db.execute('SELECT management_token_hash FROM subscriptions WHERE id=?',(sid,)).fetchone()
        if not row or not hmac.compare_digest(row[0],hashlib.sha256(token.encode()).digest()):
            raise web.HTTPUnauthorized()

    def update(self,sid,token,data,baselines=None):
        incoming,outgoing,updates,minimum,accounts=validate_preferences(data)
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self.authorize(db,sid,token)
            db.execute('UPDATE subscriptions SET notify_receivable=?,notify_outgoing=?,notify_updates=?,min_receive_raw=?,updated_at=? WHERE id=?',(incoming,outgoing,updates,minimum,int(time.time()),sid))
            # Legacy clients omit presentation fields; preserve prior explicit consent.
            if 'language' in data:
                db.execute('UPDATE subscriptions SET language=? WHERE id=?',(data['language'],sid))
            if 'showAmounts' in data:
                db.execute('UPDATE subscriptions SET show_amounts=? WHERE id=?',(int(data['showAmounts']),sid))
            previous={r[0] for r in db.execute('SELECT account FROM subscription_accounts WHERE subscription_id=?',(sid,))}
            db.executemany('DELETE FROM subscription_accounts WHERE subscription_id=? AND account=?',[(sid,a) for a in previous-set(accounts)])
            db.executemany('INSERT INTO subscription_accounts VALUES (?,?)',[(sid,a) for a in set(accounts)-previous])

            self.install_baselines(db,sid,self.scopes(data),baselines)

    def delete(self,sid,token):
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self.authorize(db,sid,token)
            db.execute('DELETE FROM subscriptions WHERE id=?',(sid,))


def client_bucket(request):
    # The dedicated header is overwritten by the local Apache reverse proxy.
    # Never trust X-Forwarded-For or headers received over a remote socket.
    try:
        peer=request.transport.get_extra_info('peername')
        if not peer or not ipaddress.ip_address(peer[0]).is_loopback:
            raise ValueError('not a local proxy')
        values=request.headers.getall('X-Nault-Client-IP',[])
        if len(values)!=1 or '%' in values[0]: raise ValueError('invalid client')
        addr=ipaddress.ip_address(values[0])
        if isinstance(addr,ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr=addr.ipv4_mapped
        if isinstance(addr,ipaddress.IPv6Address):
            return str(ipaddress.ip_network((addr,64),strict=False))
        return str(addr)
    except (ValueError,TypeError,AttributeError,IndexError):
        raise web.HTTPForbidden() from None


def install_routes(app,store,*,enabled=False,initializer=None,trust_local_proxy=False):
    # enabled=True is used only by isolated unit tests at this stage.
    attempts=deque()
    enrollment_lock=asyncio.Lock()
    async def snapshot(scopes):
        if initializer is None: return None
        if not scopes: return {}
        try:
            return await asyncio.wait_for(initializer(scopes),timeout=7)
        except Exception:
            raise web.HTTPServiceUnavailable() from None
    def check_origin(request):
        if request.headers.getall('Origin',[]) != [ORIGIN] or request.headers.get('Sec-Fetch-Site','same-origin')!='same-origin':
            raise web.HTTPForbidden()
    def capability(request):
        sid=request.match_info['id']
        auth=request.headers.get('Authorization','')
        if not re.fullmatch(r'[A-Za-z0-9_-]{32}',sid) or not re.fullmatch(r'Bearer [A-Za-z0-9_-]{43}',auth):
            raise web.HTTPUnauthorized()
        return sid,auth[7:]
    async def body(request):
        if request.content_type!='application/json':
            raise web.HTTPUnsupportedMediaType()
        def unique(pairs):
            out={}
            for k,v in pairs:
                if k in out: raise ValueError('duplicate key')
                out[k]=v
            return out
        try:
            return json.loads(await request.read(),object_pairs_hook=unique)
        except (ValueError,UnicodeError):
            raise web.HTTPBadRequest() from None
    async def create(request):
        check_origin(request)
        if not enabled: raise web.HTTPServiceUnavailable()
        client=client_bucket(request) if trust_local_proxy else None
        now=time.monotonic()
        while attempts and now-attempts[0][0]>=60: attempts.popleft()
        if len(attempts)>=REGISTRATIONS_PER_MINUTE: raise web.HTTPTooManyRequests()
        # Bounded by the global quota; no IP addresses persisted or logged.
        if client is not None and sum(key==client for _,key in attempts)>=REGISTRATIONS_PER_CLIENT:
            raise web.HTTPTooManyRequests()
        attempts.append((now,client))
        try:
            data=await body(request)
            scopes=store.scopes(data,True)
            validate_subscription(data['subscription'])
            if enrollment_lock.locked(): raise web.HTTPTooManyRequests()
            async with enrollment_lock:
                result=store.create(data,await snapshot(scopes))
        except (ValueError,TypeError,OverflowError): raise web.HTTPBadRequest() from None
        return web.json_response(result,status=201,headers={'Cache-Control':'no-store'})
    async def update(request):
        check_origin(request)
        if not enabled: raise web.HTTPServiceUnavailable()
        sid,token=capability(request)
        try:
            data=await body(request)
            if enrollment_lock.locked(): raise web.HTTPTooManyRequests()
            async with enrollment_lock:
                scopes=store.missing_scopes(sid,token,data) if initializer is not None else set()
                store.update(sid,token,data,await snapshot(scopes))
        except (ValueError,TypeError,OverflowError): raise web.HTTPBadRequest() from None
        return web.Response(status=204,headers={'Cache-Control':'no-store'})
    async def delete(request):
        check_origin(request)
        store.delete(*capability(request))
        return web.Response(status=204,headers={'Cache-Control':'no-store'})
    def json_errors(handler):
        async def wrapped(request):
            try:
                return await handler(request)
            except web.HTTPException as exc:
                return web.json_response({'error':exc.reason},status=exc.status,headers={'Cache-Control':'no-store'})
        return wrapped
    app.router.add_post('/api/push/subscriptions',json_errors(create))
    app.router.add_put('/api/push/subscriptions/{id}',json_errors(update))
    app.router.add_delete('/api/push/subscriptions/{id}',json_errors(delete))
