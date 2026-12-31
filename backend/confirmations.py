"""RsNano read-only monitoring and durable transaction outbox (no delivery)."""
import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import time
from contextlib import closing

import aiohttp
from subscriptions import valid_account, ALPHABET

from settings import RPC_URL as RPC, WS_URL as WS
ZERO = '0' * 64
MAX_PENDING = 512
PAGE = 32
LOG = logging.getLogger('nault-push.confirmations')
SCHEMA = '''
CREATE TABLE watch_state (
 subscription_id TEXT NOT NULL,
 account TEXT NOT NULL,
 direction TEXT NOT NULL CHECK(direction IN ('incoming','outgoing')),
 generation TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
 ready INTEGER NOT NULL DEFAULT 0 CHECK(ready IN (0,1)),
 frontier TEXT,
 height INTEGER,
 scan_head TEXT,
 scan_height INTEGER,
 target_head TEXT,
 target_height INTEGER,
 PRIMARY KEY(subscription_id,account,direction),
 FOREIGN KEY(subscription_id,account) REFERENCES subscription_accounts(subscription_id,account) ON DELETE CASCADE
);
CREATE INDEX idx_watch_account ON watch_state(account,direction);
CREATE TABLE incoming_seen (
 generation TEXT NOT NULL REFERENCES watch_state(generation) ON DELETE CASCADE,
 send_hash TEXT NOT NULL,
 PRIMARY KEY(generation,send_hash)
);
CREATE TABLE transaction_outbox (
 id INTEGER PRIMARY KEY,
 generation TEXT NOT NULL REFERENCES watch_state(generation) ON DELETE CASCADE,
 send_hash TEXT NOT NULL,
 amount_raw TEXT NOT NULL,
 created_at INTEGER NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','delivered','discarded')),
 attempts INTEGER NOT NULL DEFAULT 0,
 next_attempt_at INTEGER NOT NULL DEFAULT 0,
 UNIQUE(generation,send_hash)
);
CREATE INDEX idx_outbox_pending ON transaction_outbox(status,next_attempt_at);
CREATE TRIGGER watch_preferences_revoked AFTER UPDATE OF notify_receivable,notify_outgoing ON subscriptions
BEGIN
 DELETE FROM watch_state WHERE subscription_id=NEW.id AND
 ((direction='incoming' AND NEW.notify_receivable=0) OR (direction='outgoing' AND NEW.notify_outgoing=0));
END;
PRAGMA user_version=2;
'''

class ProtocolError(Exception): pass


def hash64(value):
    if not isinstance(value,str) or not re.fullmatch(r'[0-9a-fA-F]{64}',value):
        raise ProtocolError('hash format')
    return value.upper()


def number(value, maximum):
    if type(value) not in (str,int) or not re.fullmatch(r'[0-9]{1,39}',str(value)):
        raise ProtocolError('number format')
    n=int(value)
    if n>maximum: raise ProtocolError('number range')
    return n


def flag(value):
    if value is True or type(value) is int and value==1 or value in ('1','true'): return True
    if value is False or type(value) is int and value==0 or value in ('0','false'): return False
    raise ProtocolError('boolean format')


def account(value):
    if isinstance(value,str) and value.startswith('xrb_'): value='nano_'+value[4:]
    if not valid_account(value): raise ProtocolError('account checksum')
    return value


def address(key):
    def enc(n,size): return ''.join(ALPHABET[(n>>(5*i))&31] for i in reversed(range(size)))
    return 'nano_'+enc(int.from_bytes(key,'big'),52)+enc(int.from_bytes(hashlib.blake2b(key,digest_size=5).digest()[::-1],'big'),8)


def migrate(store):
    with closing(store.connect()) as db:
        v=db.execute('PRAGMA user_version').fetchone()[0]
        if v==1: db.executescript('BEGIN IMMEDIATE;\n'+SCHEMA+'\nCOMMIT;')
        elif v not in (2,3,4,5): raise RuntimeError('unexpected monitor schema')
        if v in (1,2):
            db.executescript("""BEGIN IMMEDIATE;
                ALTER TABLE subscriptions ADD COLUMN language TEXT NOT NULL DEFAULT 'en';
                ALTER TABLE subscriptions ADD COLUMN show_amounts INTEGER NOT NULL DEFAULT 0 CHECK(show_amounts IN (0,1));
                PRAGMA user_version=3;
                COMMIT;""")


class Monitor:
    def __init__(self,store):
        self.store=store
        self.ws_connected=False
        self.rpc_errors=0
        self.ws_events=0
        self.verified_sends=0
        self.reconciliation_errors=0
        self.last_scan_ok=None
        self.failed_watches=set()
        self.last_generation=''
        self.session=None
        self.incoming_lock=asyncio.Lock()
        self.marker_cursor={}

    async def rpc(self,action,**kwargs):
        # Only read-only operations from a fixed local node are ever sent.
        if action not in ('version','block_info','account_info','account_history','receivable','receivable_exists'):
            raise ProtocolError('RPC action not allowed')
        async with self.session.post(RPC,json={'action':action,**kwargs},allow_redirects=False) as response:
            response.raise_for_status()
            data=await response.json()
        if not isinstance(data,dict): raise ProtocolError('RPC format')
        if 'error' in data:
            if action=='account_info' and data['error']=='Account not found': return None
            raise ProtocolError('RPC rejected')
        return data

    def health(self):
        with closing(self.store.connect()) as db:
            total,ready=db.execute('SELECT count(*),coalesce(sum(ready),0) FROM watch_state').fetchone()
            queued=db.execute("SELECT count(*) FROM transaction_outbox WHERE status='pending'").fetchone()[0]
        return {'rsnano_websocket':self.ws_connected,'watch_scopes':total,'watch_scopes_ready':ready,
                'pending_notifications':queued,'websocket_events':self.ws_events,'verified_sends':self.verified_sends,
                'verification_errors':self.rpc_errors,'reconciliation_errors':self.reconciliation_errors,'reconciliation_degraded':bool(self.failed_watches),
                'last_reconciliation_ok':self.last_scan_ok,'delivery_enabled':False}

    def refresh_watches(self):
        # State rows are generated only for current consent. Existing rows are preserved.
        with closing(self.store.connect()) as db, db:
            for direction,col in (('incoming','notify_receivable'),('outgoing','notify_outgoing')):
                db.execute(f'''INSERT OR IGNORE INTO watch_state(subscription_id,account,direction)
                    SELECT a.subscription_id,a.account,? FROM subscription_accounts a
                    JOIN subscriptions s ON s.id=a.subscription_id WHERE s.{col}=1''',(direction,))
            rows=db.execute('SELECT generation FROM watch_state').fetchall()
        active={r[0] for r in rows}
        self.failed_watches.intersection_update(active)
        self.marker_cursor={gen:cursor for gen,cursor in self.marker_cursor.items() if gen in active}

    def next_watch(self):
        with closing(self.store.connect()) as db:
            db.row_factory=sqlite3.Row
            row=db.execute('SELECT * FROM watch_state WHERE generation>? ORDER BY generation LIMIT 1',(self.last_generation,)).fetchone()
            if row is None: row=db.execute('SELECT * FROM watch_state ORDER BY generation LIMIT 1').fetchone()
        if row is not None: self.last_generation=row['generation']
        return row

    async def verify_send(self,h,source=None,destination=None,amount=None):
        h=hash64(h)
        d=await self.rpc('block_info',hash=h,json_block=True)
        if not flag(d.get('confirmed')) or d.get('subtype')!='send': raise ProtocolError('not confirmed send')
        b=d.get('contents')
        if isinstance(b,str): b=json.loads(b)
        if not isinstance(b,dict) or b.get('type')!='state': raise ProtocolError('not state send')
        src=account(d.get('block_account'))
        if account(b.get('account'))!=src: raise ProtocolError('source mismatch')
        dest=address(bytes.fromhex(hash64(b.get('link'))))
        if b.get('link_as_account') is not None and account(b['link_as_account'])!=dest: raise ProtocolError('destination mismatch')
        n=number(d.get('amount'),2**128-1)
        height=number(d.get('height'),2**63-1)
        if not n or not height or source is not None and src!=source or destination is not None and dest!=destination or amount is not None and n!=amount:
            raise ProtocolError('send mismatch')
        self.verified_sends+=1
        return h,src,dest,n,height

    async def still_receivable(self,h):
        d=await self.rpc('receivable_exists',hash=h,include_only_confirmed=True)
        return flag(d.get('exists'))

    def queue(self,db,generation,event,direction):
        h,src,dest,amount,height=event
        row=db.execute('''SELECT w.ready,w.account,w.direction,w.height,s.min_receive_raw FROM watch_state w
            JOIN subscriptions s ON s.id=w.subscription_id WHERE w.generation=?''',(generation,)).fetchone()
        if not row or not row[0] or row[2]!=direction or row[1]!=(dest if direction=='incoming' else src): return
        if direction=='incoming':
            # Mark both eligible and below-threshold blocks as seen. A threshold
            # change never turns an old pending block into a new alert.
            if db.execute('SELECT 1 FROM incoming_current_seen WHERE generation=? AND send_hash=?',(generation,h)).fetchone(): return
            if not db.execute('INSERT OR IGNORE INTO incoming_seen(generation,send_hash,seen_at) VALUES (?,?,?)',
                              (generation,h,int(time.time()))).rowcount: return
            if amount<int(row[4]): return
        elif height<=row[3]: return
        elif db.execute('UPDATE outgoing_current_seen SET height=? WHERE generation=? AND send_hash=?',
                        (height,generation,h)).rowcount: return
        db.execute('INSERT OR IGNORE INTO transaction_outbox(generation,send_hash,amount_raw,created_at,send_height) VALUES (?,?,?,?,?)',
                   (generation,h,str(amount),int(time.time()),height))

    async def on_confirmation(self,data):
        if not isinstance(data,dict) or data.get('topic')!='confirmation': return
        self.ws_events+=1
        m=data.get('message',{}); b=m.get('block',{})
        if b.get('type')!='state' or b.get('subtype')!='send': return
        src=account(m.get('account')); dest=account(b.get('link_as_account'))
        with closing(self.store.connect()) as db:
            rows=db.execute('''SELECT generation,direction FROM watch_state WHERE ready=1 AND
                ((account=? AND direction='outgoing') OR (account=? AND direction='incoming'))''',(src,dest)).fetchall()
        if not rows: return
        event=await self.verify_send(m.get('hash'),src,dest,number(m.get('amount'),2**128-1))
        incoming=any(d=='incoming' for _,d in rows)
        # Outgoing alerts must not depend on a successful pending RPC.
        with closing(self.store.connect()) as db,db:
            for gen,d in rows:
                if d=='outgoing': self.queue(db,gen,event,d)
        if incoming:
            # Serialize pending checks and marker retirement against reconciliation.
            async with self.incoming_lock:
                if await self.still_receivable(event[0]):
                    with closing(self.store.connect()) as db,db:
                        for gen,d in rows:
                            if d=='incoming': self.queue(db,gen,event,d)

    async def pending_snapshot(self,dest):
        d=await self.rpc('receivable',account=dest,count=str(MAX_PENDING+1),source=True,include_only_confirmed=True)
        blocks=d.get('blocks')
        if blocks in ('',[]): blocks={}
        if not isinstance(blocks,dict) or len(blocks)>MAX_PENDING: raise ProtocolError('pending reconciliation limit')
        return {hash64(h):v for h,v in blocks.items()}

    async def enrollment_snapshot(self,scopes):
        semaphore=asyncio.Semaphore(8)
        async def one(acct,direction):
            async with semaphore:
                if direction=='outgoing': return (acct,direction),await self.confirmed_frontier(acct)
                return (acct,direction),set(await self.pending_snapshot(acct))
        tasks=[asyncio.create_task(one(a,d)) for a,d in sorted(scopes)]
        try:
            return dict(await asyncio.gather(*tasks))
        finally:
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)

    async def incoming(self,w):
        gen=w['generation']; dest=w['account']
        # Serialize only the RPC snapshot and retirement, not the whole scan.
        async with self.incoming_lock:
            with closing(self.store.connect()) as db:
                current={r[0] for r in db.execute('SELECT send_hash FROM incoming_current_seen WHERE generation=?',(gen,))}
            hashes=await self.pending_snapshot(dest)
            if not w['ready']:
                with closing(self.store.connect()) as db,db:
                    if db.execute('UPDATE watch_state SET ready=1 WHERE generation=? AND ready=0',(gen,)).rowcount:
                        db.executemany('INSERT OR IGNORE INTO incoming_seen(generation,send_hash,seen_at) VALUES (?,?,?)',
                                       [(gen,h,int(time.time())) for h in hashes])
                return
            with closing(self.store.connect()) as db,db:
                # The snapshot is complete and confirmed. On RPC failure, no
                # marker is removed. New compact markers created during the RPC
                # are deliberately excluded until a subsequent snapshot.
                db.executemany('DELETE FROM incoming_current_seen WHERE generation=? AND send_hash=?',
                               [(gen,h) for h in current-set(hashes)])
                seen={r[0] for r in db.execute('SELECT send_hash FROM incoming_seen WHERE generation=? UNION SELECT send_hash FROM incoming_current_seen WHERE generation=?',(gen,gen))}
        for h in sorted(set(hashes)-seen)[:PAGE]:
            v=hashes[h]
            if not isinstance(v,dict): raise ProtocolError('receivable entry format')
            event=await self.verify_send(h,account(v.get('source')),dest,number(v.get('amount'),2**128-1))
            async with self.incoming_lock:
                if await self.still_receivable(h):
                    with closing(self.store.connect()) as db,db: self.queue(db,gen,event,'incoming')

    async def confirmed_frontier(self,src):
        d=await self.rpc('account_info',account=src,include_confirmed=True)
        if d is None: return ZERO,0
        height=number(d.get('confirmed_height',d.get('confirmation_height')),2**63-1)
        frontier=hash64(d.get('confirmed_frontier',d.get('confirmation_height_frontier')))
        if (height==0)!=(frontier==ZERO): raise ProtocolError('frontier inconsistent')
        return frontier,height

    async def resolve_outgoing_markers(self,w):
        gen=w['generation']
        with closing(self.store.connect()) as db:
            unknown=db.execute('SELECT send_hash FROM outgoing_current_seen WHERE generation=? AND height IS NULL AND send_hash>? ORDER BY send_hash LIMIT ?',
                               (gen,self.marker_cursor.get(gen,''),1)).fetchall()
        self.marker_cursor[gen]=unknown[-1][0] if unknown else ''
        for (h,) in unknown:
            try:
                event=await self.verify_send(h,source=w['account'])
            except (ProtocolError,aiohttp.ClientError,asyncio.TimeoutError):
                # The marker is safer than a duplicate while RPC cannot prove its height.
                continue
            with closing(self.store.connect()) as db,db:
                db.execute('UPDATE outgoing_current_seen SET height=? WHERE generation=? AND send_hash=?',
                           (event[4],gen,h))
        with closing(self.store.connect()) as db,db:
            db.execute('''DELETE FROM outgoing_current_seen WHERE generation=? AND height<=
                       (SELECT height FROM watch_state WHERE generation=?)''',(gen,gen))

    async def outgoing(self,w):
        gen=w['generation']; src=w['account']
        if not w['ready']:
            head,height=await self.confirmed_frontier(src)
            with closing(self.store.connect()) as db,db:
                db.execute('UPDATE watch_state SET ready=1,frontier=?,height=? WHERE generation=? AND ready=0',(head,height,gen))
            return
        await self.resolve_outgoing_markers(w)
        head=w['scan_head']; height=w['scan_height']; target=w['target_head']; target_height=w['target_height']
        if head is None:
            target,target_height=await self.confirmed_frontier(src)
            if target_height<w['height'] or target_height==w['height'] and target!=w['frontier']: raise ProtocolError('confirmed frontier regressed')
            if target_height==w['height']: return
            head,height=target,target_height
        count=min(PAGE,height-w['height'])
        if count<=0: raise ProtocolError('invalid scan cursor')
        d=await self.rpc('account_history',account=src,head=head,count=str(count),raw=True)
        entries=d.get('history')
        if not isinstance(entries,list) or len(entries)!=count: raise ProtocolError('incomplete history page')
        events=[]
        for entry in entries:
            if not isinstance(entry,dict) or hash64(entry.get('hash'))!=head or number(entry.get('height'),2**63-1)!=height or not flag(entry.get('confirmed')):
                raise ProtocolError('noncontiguous confirmed history')
            if entry.get('type')=='send' or entry.get('subtype')=='send':
                event=await self.verify_send(head,source=src,amount=number(entry.get('amount'),2**128-1))
                if event[4]!=height: raise ProtocolError('send height mismatch')
                events.append(event)
            elif entry.get('type')=='state' and entry.get('subtype') not in ('open','receive','change','epoch'):
                raise ProtocolError('unknown state subtype')
            elif entry.get('type') not in ('state','open','receive','change','epoch'):
                raise ProtocolError('unknown history type')
            head=hash64(entry.get('previous',ZERO)); height-=1
        if height==w['height'] and head!=w['frontier']: raise ProtocolError('checkpoint mismatch')
        with closing(self.store.connect()) as db,db:
            # Commit the page and its durable scan cursor together. Repeated
            # confirmations and restarts cannot duplicate a logical delivery.
            for event in events: self.queue(db,gen,event,'outgoing')
            if height==w['height']:
                db.execute('UPDATE watch_state SET frontier=?,height=?,scan_head=NULL,scan_height=NULL,target_head=NULL,target_height=NULL WHERE generation=?',(target,target_height,gen))
                db.execute('DELETE FROM outgoing_current_seen WHERE generation=? AND height<=?',(gen,target_height))
            else:
                db.execute('UPDATE watch_state SET scan_head=?,scan_height=?,target_head=?,target_height=? WHERE generation=?',(head,height,target,target_height,gen))

    async def reconcile_once(self):
        self.refresh_watches(); w=self.next_watch()
        if w is None:
            self.last_scan_ok=int(time.time()); return
        try:
            await (self.incoming(w) if w['direction']=='incoming' else self.outgoing(w))
        except Exception:
            self.reconciliation_errors+=1
            if w['generation'] not in self.failed_watches: LOG.warning('Reconciliation failed; checkpoint retained')
            self.failed_watches.add(w['generation'])
        else:
            self.failed_watches.discard(w['generation']); self.last_scan_ok=int(time.time())

    async def reconcile_loop(self):
        while True:
            try: await self.reconcile_once()
            except Exception:
                self.reconciliation_errors+=1; LOG.warning('Reconciliation loop failed; retrying')
            await asyncio.sleep(1 if self.last_generation else 5)

    async def websocket_loop(self):
        delay=1
        while True:
            try:
                async with self.session.ws_connect(WS,heartbeat=15,max_msg_size=256*1024) as ws:
                    await ws.send_json({'action':'subscribe','topic':'confirmation','ack':True})
                    deadline=asyncio.get_running_loop().time()+10
                    while not self.ws_connected:
                        left=deadline-asyncio.get_running_loop().time()
                        if left<=0: raise ProtocolError('no subscription ACK')
                        msg=await ws.receive(timeout=left)
                        if msg.type!=aiohttp.WSMsgType.TEXT: raise ProtocolError('no subscription ACK')
                        data=json.loads(msg.data)
                        if isinstance(data,dict) and data.get('ack')=='subscribe': self.ws_connected=True
                    LOG.info('RsNano confirmation WebSocket subscribed'); delay=1
                    async for msg in ws:
                        if msg.type!=aiohttp.WSMsgType.TEXT: continue
                        try: await self.on_confirmation(json.loads(msg.data))
                        except Exception:
                            self.rpc_errors+=1
                            # Avoid per-block log spam and any account metadata.
                            if self.rpc_errors==1 or self.rpc_errors%100==0: LOG.warning('Confirmation verification failed; reconciliation will retry')
            except Exception:
                pass
            finally:
                self.ws_connected=False
            LOG.warning('RsNano WebSocket disconnected; retrying')
            await asyncio.sleep(delay); delay=min(delay*2,60)

    async def lifecycle(self,app):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5),trust_env=False) as session:
            self.session=session
            tasks=[asyncio.create_task(self.websocket_loop()),asyncio.create_task(self.reconcile_loop())]
            try: yield
            finally:
                for task in tasks: task.cancel()
                await asyncio.gather(*tasks,return_exceptions=True)
                self.session=None
