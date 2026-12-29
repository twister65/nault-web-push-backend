"""Private, idempotent release events and durable delivery queue."""
import hashlib
import json
import re
import time
from contextlib import closing
from aiohttp import web
from notification_text import LANGUAGES

TEXT = {
 'en': ('Nault update available', 'Nault {version} is available. Open Nault to update.'),
 'fr': ('Nouvelle version de Nault disponible', 'Nault {version} est disponible. Ouvrez Nault pour effectuer la mise à jour.'),
 'de': ('Nault-Update verfügbar', 'Nault {version} ist verfügbar. Öffnen Sie Nault zum Aktualisieren.'),
 'es': ('Actualización de Nault disponible', 'Nault {version} está disponible. Abre Nault para actualizar.'),
 'it': ('Aggiornamento di Nault disponibile', 'Nault {version} è disponibile. Apri Nault per aggiornare.'),
 'pt-BR': ('Atualização do Nault disponível', 'Nault {version} está disponível. Abra o Nault para atualizar.'),
 'nl': ('Nault-update beschikbaar', 'Nault {version} is beschikbaar. Open Nault om bij te werken.'),
 'da': ('Nault-opdatering tilgængelig', 'Nault {version} er tilgængelig. Åbn Nault for at opdatere.'),
 'nb': ('Nault-oppdatering tilgjengelig', 'Nault {version} er tilgjengelig. Åpne Nault for å oppdatere.'),
 'fi': ('Nault-päivitys saatavilla', 'Nault {version} on saatavilla. Avaa Nault päivittääksesi.'),
 'ja': ('Nault の更新が利用可能です', 'Nault {version} が利用可能です。Nault を開いて更新してください。'),
 'ko': ('Nault 업데이트 사용 가능', 'Nault {version}을 사용할 수 있습니다. Nault를 열어 업데이트하세요.'),
 'zh-CN': ('Nault 有新版本', 'Nault {version} 已发布。请打开 Nault 进行更新。'),
 'zh-HK': ('Nault 有新版本', 'Nault {version} 已推出。請開啟 Nault 進行更新。'),
}
SCHEMA = """
CREATE TABLE release_deployments (
 deployment_id TEXT PRIMARY KEY,
 version TEXT NOT NULL,
 revision TEXT NOT NULL,
 deployed_at INTEGER NOT NULL,
 baseline INTEGER NOT NULL CHECK(baseline IN (0,1))
);
CREATE TABLE release_outbox (
 id INTEGER PRIMARY KEY,
 subscription_id TEXT NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
 deployment_id TEXT NOT NULL REFERENCES release_deployments(deployment_id) ON DELETE CASCADE,
 created_at INTEGER NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','delivered','discarded')),
 attempts INTEGER NOT NULL DEFAULT 0,
 next_attempt_at INTEGER NOT NULL DEFAULT 0,
 UNIQUE(subscription_id,deployment_id)
);
CREATE INDEX idx_release_pending ON release_outbox(status,next_attempt_at,id);
CREATE TRIGGER release_optout AFTER UPDATE OF notify_updates ON subscriptions
 WHEN NEW.notify_updates=0 BEGIN
 UPDATE release_outbox SET status='discarded' WHERE subscription_id=NEW.id AND status='pending';
 END;
PRAGMA user_version=4;
"""


def migrate_releases(store):
    with closing(store.connect()) as db:
        v=db.execute('PRAGMA user_version').fetchone()[0]
        if v==3:
            db.executescript('BEGIN IMMEDIATE;\n'+SCHEMA+'\nCOMMIT;')
        elif v not in (4,5):
            raise RuntimeError('unexpected release schema')


def record(store, data):
    if not isinstance(data,dict) or set(data)!={'deploymentId','version','revision','baseline'}:
        raise ValueError('invalid release fields')
    fingerprint,version,revision,baseline=(data[k] for k in ('deploymentId','version','revision','baseline'))
    if (not isinstance(fingerprint,str) or not re.fullmatch(r'[0-9a-f]{64}',fingerprint) or
        not isinstance(revision,str) or not re.fullmatch(r'[0-9a-f]{40}',revision) or
        not isinstance(version,str) or not re.fullmatch(r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:-[0-9A-Za-z.-]{1,40})?',version) or
        type(baseline) is not bool):
        raise ValueError('invalid release metadata')
    now=int(time.time())
    with closing(store.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        previous=db.execute('SELECT 1 FROM release_fingerprints WHERE deployment_id=?',(fingerprint,)).fetchone()
        if previous:
            # A known fingerprint is never announced again, including rollback.
            return {'duplicate':True,'queued':0}
        initialized=bool(db.execute('SELECT 1 FROM release_fingerprints LIMIT 1').fetchone())
        if baseline == initialized:
            raise ValueError('baseline required first; subsequent events cannot be baseline')
        db.execute('INSERT INTO release_fingerprints VALUES (?)',(fingerprint,))
        db.execute('INSERT INTO release_deployments VALUES (?,?,?,?,?)',(fingerprint,version,revision,now,int(baseline)))
        queued=0
        if not baseline:
            queued=db.execute("""INSERT INTO release_outbox(subscription_id,deployment_id,created_at)
                SELECT id,?,? FROM subscriptions WHERE notify_updates=1""",(fingerprint,now)).rowcount
        return {'duplicate':False,'queued':queued,'baseline':baseline}


def install_release_route(app, store):
    async def release(request):
        if request.content_type!='application/json':
            raise web.HTTPUnsupportedMediaType()
        def unique(pairs):
            result={}
            for k,v in pairs:
                if k in result: raise ValueError('duplicate field')
                result[k]=v
            return result
        try:
            data=json.loads(await request.read(),object_pairs_hook=unique)
            result=record(store,data)
        except (ValueError,UnicodeError,TypeError):
            return web.json_response({'error':'invalid release event'},status=400,headers={'Cache-Control':'no-store'})
        return web.json_response(result,headers={'Cache-Control':'no-store'})
    app.router.add_post('/internal/releases',release)


def next_release(db,now):
    return db.execute("""SELECT o.*, 'release' AS direction, s.subscription_ciphertext,
            s.language, d.version FROM release_outbox o
            JOIN subscriptions s ON s.id=o.subscription_id
            JOIN release_deployments d ON d.deployment_id=o.deployment_id
            WHERE o.status='pending' AND o.next_attempt_at<=? AND s.notify_updates=1
            ORDER BY o.next_attempt_at,o.id LIMIT 1""",(now,)).fetchone()


def payload(row):
    language=row['language'] if row['language'] in LANGUAGES else 'en'
    title,body=TEXT[language]
    tag=hashlib.sha256(('release:'+row['deployment_id']).encode()).hexdigest()
    return json.dumps({'notification':{'title':title,'body':body.format(version=row['version']),
        'tag':'nault-release-'+tag,'data':{'onActionClick':{'default':{'operation':'focusLastFocusedOrOpen','url':'/'}}}}},ensure_ascii=False).encode()
