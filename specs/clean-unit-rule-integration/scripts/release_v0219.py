"""Deploy automatic unit processing over the exact running role image."""
import hashlib,json,os,re,subprocess,sys,time,urllib.request
from pathlib import Path
ROOT=Path('/srv/xiaoniu/beijing/clean')
RELEASE=ROOT/'releases/v0.2.19-20261008-units-auto'
PREVIOUS=ROOT/'releases/v0.2.18-20261008-roles'
OLD=['clean-prod-app-1','clean-dictionary-prod-app-1','clean-unit-prod-app-1','clean-role-prod-app-1']
NEW='clean-unit-auto-prod-app-1'
IMAGE='housing-cleaner:v0.2.19-unit-auto-oss'
BASE='sha256:676b09f8c9bbb19456cdaffa5c670425eea1bf422205cabcda99dc201d2b1d18'
GATEWAY='xiaoniu-shared-https'
def run(*args):return subprocess.check_output(args,text=True).strip()
def inspect(name):return json.loads(run('docker','inspect',name))[0]
def identity(name):
 d=inspect(name);return {'id':d['Id'],'started':d['State']['StartedAt']}
def env(name):return dict(v.split('=',1) for v in inspect(name)['Config']['Env'] if '=' in v)
def get(url):
 with urllib.request.urlopen(url,timeout=30) as r:return r.read()
def unchanged():
 before=json.loads((RELEASE/'before.json').read_text())
 for n in OLD:assert identity(n)==before['containers'][n] and inspect(n)['State']['Running'],'Old service changed: '+n
 assert (ROOT/'current').resolve()==PREVIOUS,'Production baseline changed'
def verify_files():
 m=json.loads((RELEASE/'source-manifest.json').read_text())
 for p,h in m['files'].items():assert hashlib.sha256((RELEASE/p).read_bytes()).hexdigest()==h,'Staged file changed: '+p
 return m

def prepare():
 assert (ROOT/'current').resolve()==PREVIOUS
 assert inspect(OLD[-1])['Image']==BASE
 assert not (RELEASE/'.env.production').exists()
 assert not run('docker','ps','-a','-q','--filter','name=^/'+NEW+'$')
 assert not run('docker','ps','--filter','publish=18769','-q')
 verify_files()
 values=env(OLD[-1]);assert values['PHONE_WORKER_ENABLED']=='false' and values['UNIT_RULES_ENABLED']=='false'
 assert values['STORAGE_BACKEND']=='oss' and values['DB_SCHEMA']=='clean'
 values.update(PHONE_WORKER_ENABLED='false',UNIT_RULES_ENABLED='true',LEGACY_CLEAN_UPSTREAM='http://clean-role-prod-app-1:8765')
 assert all('\n' not in v and '\r' not in v for v in values.values())
 fd=os.open(RELEASE/'.env.production',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
 with os.fdopen(fd,'w') as f:f.write(''.join(f'{k}={v}\n' for k,v in values.items()))
 config={'services':{'app':{'image':IMAGE,'restart':'unless-stopped','env_file':[{'path':str(RELEASE/'.env.production'),'format':'raw'}],'ports':['127.0.0.1:18769:8765'],'volumes':['work_data:/tmp/housing-cleaner'],'networks':['infra']}},'volumes':{'work_data':{'external':True,'name':'clean-prod_work_data'}},'networks':{'infra':{'external':True,'name':'1panel-network'}}}
 limit=inspect(OLD[-1])['HostConfig'].get('Memory')
 if limit:config['services']['app']['mem_limit']=limit
 (RELEASE/'compose.release.json').write_text(json.dumps(config,indent=2))
 (RELEASE/'before.json').write_text(json.dumps({'containers':{n:identity(n) for n in OLD},'current':str(PREVIOUS)},indent=2))
 print('Prepared independent candidate from live role image; no migrations')

def build():
 unchanged();verify_files()
 with (RELEASE/'build.log').open('w') as log:subprocess.run(['docker','build','-t',IMAGE,str(RELEASE)],stdout=log,stderr=subprocess.STDOUT,check=True)
 subprocess.run(['docker','compose','-p','clean-unit-auto-prod','-f',str(RELEASE/'compose.release.json'),'up','-d','--no-build','--wait','--wait-timeout','120'],check=True)
 for attempt in range(30):
  try:assert json.loads(get('http://127.0.0.1:18769/healthz'))=={'ok':True};break
  except Exception:
   if attempt==29:raise
   time.sleep(1)
 schema=json.loads(get('http://127.0.0.1:18769/openapi.json'));assert schema['info']['version']=='0.2.19'
 for path in ['/api/personnel/current','/api/tasks/{task_id}/roles/export','/api/tasks/{task_id}/unit-analysis']:assert path in schema['paths']
 for p,h in verify_files()['files'].items():
  if p.startswith('backend/') or p.startswith('frontend/dist/'):
   assert run('docker','exec',NEW,'sha256sum','/app/'+p).split()[0]==h,'Image file mismatch: '+p
 for p in ['backend/storage.py','backend/role_api.py','backend/role_engine.py','backend/role_service.py','backend/role_models.py','backend/dictionary_service.py','backend/db.py']:
  assert run('docker','exec',NEW,'sha256sum','/app/'+p).split()[0]==run('docker','exec',OLD[-1],'sha256sum','/app/'+p).split()[0],'Preserved feature changed: '+p
 values=env(NEW);assert values['UNIT_RULES_ENABLED']=='true' and values['PHONE_WORKER_ENABLED']=='false'
 unchanged();print(json.dumps({'version':'0.2.19','candidateReady':True,'oldServicesUnchanged':True,'rolesAndOssPreserved':True}))

def smoke():
 unchanged()
 subprocess.run(['docker','exec','-i',NEW,'python','-'],input=(RELEASE/'automatic_smoke.py').read_text(),text=True,check=True)
 # An unauthenticated missing task travels through retained generations, ending at normal auth.
 try:get('http://127.0.0.1:18769/api/tasks/unit-release-missing/mapping')
 except urllib.error.HTTPError as e:assert e.code in (401,404),f'Legacy chain failed: {e.code}'
 else:raise AssertionError('Unauthenticated task request unexpectedly succeeded')
 unchanged();print('Anonymous automatic API/export and retained legacy chain passed')

def cutover():
 unchanged();verify_files();assert json.loads(get('http://127.0.0.1:18769/healthz'))=={'ok':True}
 path=Path(next(m['Source'] for m in inspect(GATEWAY)['Mounts'] if m['Destination']=='/etc/nginx/nginx.conf'))
 before=path.read_text();directive='proxy_pass http://127.0.0.1:18768;';assert before.count(directive)==1
 at=before.index(directive);start=before.rfind('server {',0,at)
 assert re.search(r'server_name\s+dataclean\.cfang\.com\s*;',before[start:at])
 after=before.replace(directive,'proxy_pass http://127.0.0.1:18769;')
 (RELEASE/'nginx-before.conf').write_text(before);(RELEASE/'nginx-after.conf').write_text(after)
 subprocess.run(['docker','exec','-i',GATEWAY,'sh','-c','cat > /tmp/clean-unit-auto-nginx.conf'],input=after.encode(),check=True)
 subprocess.run(['docker','exec',GATEWAY,'nginx','-t','-c','/tmp/clean-unit-auto-nginx.conf'],check=True)
 inode=path.stat().st_ino
 try:
  with path.open('w') as f:f.write(after);f.flush();os.fsync(f.fileno())
  assert path.stat().st_ino==inode
  subprocess.run(['docker','exec',GATEWAY,'nginx','-t'],check=True)
  subprocess.run(['docker','exec',GATEWAY,'nginx','-s','reload'],check=True)
  for attempt in range(10):
   if get('https://dataclean.cfang.com/')==get('http://127.0.0.1:18769/'):break
   time.sleep(1)
  else:raise AssertionError('Public page does not match candidate')
  assert json.loads(get('https://dataclean.cfang.com/openapi.json'))['info']['version']=='0.2.19'
  unchanged()
 except Exception:
  with path.open('w') as f:f.write(before);f.flush();os.fsync(f.fileno())
  subprocess.run(['docker','exec',GATEWAY,'nginx','-t'],check=True);subprocess.run(['docker','exec',GATEWAY,'nginx','-s','reload'],check=True);raise
 temp=ROOT/'current-v0219-units-auto';assert not temp.exists();temp.symlink_to(RELEASE);os.replace(temp,ROOT/'current')
 result={'version':'0.2.19','image':inspect(NEW)['Image'],'candidate':identity(NEW),'oldServicesUnchanged':True,'upstream':18769,'current':str(RELEASE),'unitRulesEnabled':True,'phoneWorkerEnabled':False}
 (RELEASE/'publication.json').write_text(json.dumps(result,indent=2));print(json.dumps(result))
if __name__=='__main__':{'prepare':prepare,'build':build,'smoke':smoke,'cutover':cutover}[sys.argv[1]]()
