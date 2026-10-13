"""Read-only capture of the two verified pre-release tasks; private server output."""
import json,subprocess,urllib.request,urllib.error,hashlib,os
from pathlib import Path
R=Path('/srv/xiaoniu/beijing/clean/releases/v0.2.22-20261013-role-bulk')
MAIN='clean-role-review-prod-app-1'
d=json.loads(subprocess.check_output(['docker','inspect',MAIN]))[0]
e=dict(x.split('=',1) for x in d['Config']['Env'] if '=' in x)
def request(path,body=None,cookie=None):
 return urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:18771'+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json',**({'Cookie':cookie} if cookie else {})}),timeout=40)
with request('/api/auth/login',{'username':e.get('ADMIN_USERNAME','admin'),'password':e['ADMIN_INITIAL_PASSWORD']}) as f:cookie=f.headers['Set-Cookie'].split(';',1)[0]
def get(path):
 with request(path,cookie=cookie) as f:return json.load(f)
try:
 assert get('/api/status')['tasks']==2,'Task inventory changed; re-inventory before migration'
 captured={'owner':get('/api/auth/me')['user'],'tasks':{}}
 for tid in ['0850d68c4b38','c4dd5ed24f96']:
  m=get(f'/api/tasks/{tid}/mapping?restore=true');assert m['state'] in ('idle','complete')
  record={'mapping':m}
  if m['state']=='complete':
   b=get(f'/api/tasks/{tid}/building-review');assert b['manualReviewComplete'] and b['lastExport'] and not b['roleExport']
   record['building']=b
   a=get(f'/api/tasks/{tid}/roles?pending=false&pageSize=50');groups=a.pop('groups');page=2
   while len(groups)<a['total']:
    groups+=get(f'/api/tasks/{tid}/roles?pending=false&pageSize=50&page={page}')['groups'];page+=1
   record['roles']={**a,'groups':groups}
  else:
   assert not m['workflow']['sourceAvailable'] and not m['workflow']['sheetResult'],'Nonempty idle task requires separate migration'
  captured['tasks'][tid]=record
 payload=json.dumps(captured,ensure_ascii=False,sort_keys=True).encode()
 path=R/'task-capture.json'
 if os.environ.get('CHECK_CAPTURE')=='true':
  assert path.read_bytes()==payload,'Task changed after capture; do not cut over'
 else:
  fd=os.open(path,os.O_CREAT|os.O_TRUNC|os.O_WRONLY,0o600)
  with os.fdopen(fd,'wb') as f:f.write(payload)
 print(json.dumps({'snapshotBytes':len(payload),'sha256':hashlib.sha256(payload).hexdigest(),'tasks':{k:{'state':v['mapping']['state'],'rows':(v['mapping']['workflow'].get('sheetResult') or {}).get('rows'),'roleGroups':v.get('roles',{}).get('total'),'manualReplacements':sum(bool(g.get('target')) for g in v.get('roles',{}).get('groups',[]))} for k,v in captured['tasks'].items()}}))
finally:request('/api/auth/logout',{},cookie).close()
