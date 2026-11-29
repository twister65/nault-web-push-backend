#!/usr/bin/env python3
"""Verify the currently served Angular PWA build, then explicitly record it locally."""
import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from urllib.parse import urlsplit
from html.parser import HTMLParser

from settings import ORIGIN, PORT, RELEASE_TOKEN_PATH

TOKEN=RELEASE_TOKEN_PATH
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise RuntimeError('redirect not allowed')
OPENER=build_opener(ProxyHandler({}),NoRedirect())

def get(path,limit=32*1024*1024):
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+',path) or '..' in path.split('/'):
        raise ValueError('invalid asset path')
    request=Request(ORIGIN+path,headers={'Cache-Control':'no-cache','Accept-Encoding':'identity'})
    with OPENER.open(request,timeout=30) as response:
        if response.status!=200: raise RuntimeError('asset unavailable')
        content=response.read(limit+1)
    if len(content)>limit: raise RuntimeError('asset too large')
    return content

class Assets(HTMLParser):
    def __init__(self): super().__init__(); self.paths=[]
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        path=a.get('src') if tag=='script' else a.get('href') if tag=='link' and a.get('rel')=='stylesheet' else None
        if path:
            u=urlsplit(path)
            if not u.scheme and not u.netloc and not u.query and not u.fragment:
                self.paths.append('/'+u.path.lstrip('/'))

def verify():
    manifest=get('/ngsw.json',8*1024*1024)
    data=json.loads(manifest)
    table=data['hashTable']; index=data['index']
    if index!='/index.html' or not isinstance(table,dict): raise RuntimeError('unexpected manifest')
    def check(path):
        content=get(path)
        if hashlib.sha1(content).hexdigest()!=table.get(path): raise RuntimeError('asset hash mismatch: '+path)
        return content
    html=check(index)
    parser=Assets(); parser.feed(html.decode('utf-8'))
    scripts=[p for p in parser.paths if p.endswith(('.js','.mjs'))]
    if not scripts: raise RuntimeError('no scripts in entry point')
    for path in sorted(set(parser.paths)): check(path)
    if get('/ngsw.json',8*1024*1024)!=manifest: raise RuntimeError('deployment changed during verification')
    # Ignore the build timestamp: an identical set of hashed assets is not a new release.
    canonical=json.dumps(table,sort_keys=True,separators=(',',':')).encode()
    return hashlib.sha256(canonical).hexdigest(),len(set(parser.paths))+1

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['verify','baseline','announce'])
    p.add_argument('--fingerprint'); p.add_argument('--version'); p.add_argument('--revision')
    a=p.parse_args()
    fingerprint,count=verify()
    print('Verified origin:',ORIGIN,'; assets:',count,flush=True)
    print('Fingerprint:',fingerprint,flush=True)
    if a.action=='verify': return
    if a.fingerprint!=fingerprint or not a.version or not a.revision:
        p.error('explicit matching --fingerprint, --version and --revision required')
    data={'deploymentId':fingerprint,'version':a.version,'revision':a.revision,'baseline':a.action=='baseline'}
    token=TOKEN.read_text().strip()
    if not re.fullmatch(r'[a-f0-9]{64}',token): raise RuntimeError('invalid local credential')
    req=Request(f'http://127.0.0.1:{PORT}/internal/releases',data=json.dumps(data).encode(),headers={'Content-Type':'application/json','X-Nault-Release-Token':token},method='POST')
    with OPENER.open(req,timeout=10) as response: print(response.read(4096).decode())
if __name__=='__main__': main()
