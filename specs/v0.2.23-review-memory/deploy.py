"""Versioned candidate; retain the previous live process for its two in-memory tasks."""
from pathlib import Path
import subprocess,json,shutil,urllib.request,time,hashlib,os,re
ROOT=Path('/srv/xiaoniu/beijing/clean')
R=ROOT/'releases/v0.2.23-20261016-review-memory'
OLD=ROOT/'releases/v0.2.22-20261013-role-bulk'
OLD_NAME='clean-role-bulk-prod-app-1';NEW='clean-review-memory-prod-app-1';GATE='xiaoniu-shared-https'
IMAGE='housing-cleaner:v0.2.23-review-memory-oss'
def out(*a):return subprocess.check_output(a,text=True).strip()
def inspect(n):return json.loads(out('docker','inspect',n))[0]
def compose(*args):subprocess.run(['docker','compose','-p','clean-review-memory-prod','-f',str(R/'compose.release.json'),*args],check=True)
def req(base,path,body=None,cookie=None):
 return urllib.request.urlopen(urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json',**({'Cookie':cookie} if cookie else {})}),timeout=45)
def verify(base):
 with req(base,'/openapi.json') as f:assert json.load(f)['info']['version']=='0.2.23'
 e=dict(x.split('=',1) for x in inspect(OLD_NAME)['Config']['Env'] if '=' in x)
 with req(base,'/api/auth/login',{'username':e.get('ADMIN_USERNAME','admin'),'password':e['ADMIN_INITIAL_PASSWORD']}) as f:c=f.headers['Set-Cookie'].split(';',1)[0]
 try:
  with req(base,'/api/review-memory/groups',cookie=c) as f:assert isinstance(json.load(f)['items'],list)
  start=time.monotonic()
  with req(base,'/api/dictionary?q=%E5%90%8D%E9%83%BD%E5%9B%AD&page=1&pageSize=10',cookie=c) as f:d=json.load(f)
  assert d['dictionaryVersion']==5 and d['total']>0
  return {'dictionaryVersion':5,'dictionarySeconds':round(time.monotonic()-start,3),'memoryGroupsReadable':True}
 finally:req(base,'/api/auth/logout',{},c).close()
if __name__=='__main__':
 assert (ROOT/'current').resolve()==OLD
 assert shutil.disk_usage(ROOT).free>2*1024**3
 old=inspect(OLD_NAME);assert old['State']['Running']
 shutil.copy2(OLD/'.env.production',R/'.env.production');(R/'.env.production').chmod(0o600)
 config={'services':{'app':{'image':IMAGE,'restart':'unless-stopped','env_file':[{'path':str(R/'.env.production'),'format':'raw'}],
  'environment':{'PHONE_WORKER_ENABLED':'false','LEGACY_CLEAN_UPSTREAM':'http://'+OLD_NAME+':8765'},
  'command':['python','-m','uvicorn','backend.app:app','--host','0.0.0.0','--port','8765','--workers','1'],
  'ports':['127.0.0.1:18773:8765'],'volumes':['work_data:/tmp/housing-cleaner',str(R)+':/release'],'networks':['infra'],'mem_limit':2147483648,
  'healthcheck':{'test':['CMD','python','-c',"import urllib.request; urllib.request.urlopen('http://localhost:8765/healthz',timeout=3)"],'interval':'10s','timeout':'5s','retries':12}}},
  'volumes':{'work_data':{'external':True,'name':'clean-prod_work_data'}},'networks':{'infra':{'external':True,'name':'1panel-network'}}}
 (R/'compose.release.json').write_text(json.dumps(config,indent=2))
 subprocess.run(['docker','build','-f',str(R/'Dockerfile'),'-t',IMAGE,str(R/'build')],check=True)
 # Only the two new memory tables and Alembic marker are added to production.
 compose('run','--rm','--no-deps','app','python','-m','alembic','-c','backend/alembic.ini','upgrade','head')
 # Use an ephemeral PostgreSQL container: the production role correctly cannot create schemas.
 import tempfile
 verify_db='clean-memory-verify-db'
 socket_dir=Path(tempfile.mkdtemp(prefix="clean-v023-pg-socket-"));socket_dir.chmod(0o777)
 assert not out('docker','ps','-aq','--filter','name=^/'+verify_db+'$')
 try:
  pg_image=inspect('1Panel-postgresql-ewaR')['Config']['Image']
  subprocess.run(['docker','run','-d','--name',verify_db,'--network','none','--memory','256m','--tmpfs','/verify-pgdata:rw,size=128m','-e','PGDATA=/verify-pgdata','-e','POSTGRES_HOST_AUTH_METHOD=trust','-v',str(socket_dir)+':/verify-pg-socket',pg_image,'postgres','-c','unix_socket_directories=/var/run/postgresql,/verify-pg-socket','-c','listen_addresses='],check=True,capture_output=True)
  for attempt in range(30):
   if subprocess.run(['docker','exec',verify_db,'pg_isready','-h','/verify-pg-socket','-U','postgres'],capture_output=True).returncode==0:break
   time.sleep(1)
  else:raise RuntimeError('Isolated PostgreSQL did not become ready')
  smoke=['docker','run','--rm','--network','none','--env-file',str(R/'.env.production'),'-e','DATABASE_URL=postgresql+psycopg://postgres@/postgres?host=/verify-pg-socket','-e','DB_SCHEMA=clean_memory_verify_20261016','-e','PHONE_WORKER_ENABLED=false','-e','STORAGE_BACKEND=disabled','-e','LEGACY_CLEAN_UPSTREAM=','-v',str(R)+':/release','-v',str(socket_dir)+':/verify-pg-socket',IMAGE]
  subprocess.run(smoke+['python','-m','alembic','-c','backend/alembic.ini','upgrade','head'],check=True)
  result=subprocess.check_output(smoke+['python','/release/cloud_smoke.py'],text=True)
  (R/'cloud-smoke.log').write_text(result)
  assert '\"estateBuildingUnitReused\": 3' in result,result
 finally:
  diagnostics=subprocess.run(['docker','logs','--tail','80',verify_db],capture_output=True,text=True)
  (R/'temporary-postgres.log').write_text(diagnostics.stdout+diagnostics.stderr)
  subprocess.run(['docker','rm','-f','-v',verify_db],check=True,capture_output=True)
  shutil.rmtree(socket_dir)
 compose('up','-d','--no-build','--wait','--wait-timeout','90')
 candidate=verify('http://127.0.0.1:18773')
 # Runtime file hashes prove the intended backend and frontend are being served.
 manifest=json.loads((R/'manifest.json').read_text())
 for p,h in manifest['files'].items():assert out('docker','exec',NEW,'sha256sum','/app/'+p).split()[0]==h,p
 # Retained task requests must behave identically before and after the proxy hop.
 e=dict(x.split('=',1) for x in old['Config']['Env'] if '=' in x)
 with req('http://127.0.0.1:18772','/api/auth/login',{'username':e.get('ADMIN_USERNAME','admin'),'password':e['ADMIN_INITIAL_PASSWORD']}) as f:c=f.headers['Set-Cookie'].split(';',1)[0]
 try:
  for path in ['/api/tasks/0850d68c4b38/mapping?restore=true','/api/tasks/c4dd5ed24f96/mapping?restore=true']:
   import urllib.error
   def read(port):
    try:
     with req('http://127.0.0.1:'+str(port),path,cookie=c) as f:return f.status,f.read()
    except urllib.error.HTTPError as f:return f.code,f.read()
   assert read(18772)==read(18773),'Retained task proxy changed response'
 finally:req('http://127.0.0.1:18772','/api/auth/logout',{},c).close()
 p=Path(next(m['Source'] for m in inspect(GATE)['Mounts'] if m['Destination']=='/etc/nginx/nginx.conf'))
 before=p.read_text();directive='proxy_pass http://127.0.0.1:18772;';assert before.count(directive)==1
 at=before.index(directive);start=before.rfind('server {',0,at)
 assert re.search(r'server_name\s+dataclean\.cfang\.com\s*;',before[start:at])
 after=before.replace(directive,'proxy_pass http://127.0.0.1:18773;')
 (R/'nginx-before.conf').write_text(before);(R/'nginx-after.conf').write_text(after)
 def config(content):
  subprocess.run(['docker','exec','-i',GATE,'sh','-c','cat > /tmp/clean-v023-nginx.conf'],input=content,text=True,check=True)
  subprocess.run(['docker','exec',GATE,'nginx','-t','-c','/tmp/clean-v023-nginx.conf'],check=True,capture_output=True)
  with p.open('w') as f:f.write(content);f.flush();os.fsync(f.fileno())
  subprocess.run(['docker','exec',GATE,'nginx','-t'],check=True,capture_output=True)
  subprocess.run(['docker','exec',GATE,'nginx','-s','reload'],check=True,capture_output=True)
 try:
  config(after)
  for attempt in range(10):
   try:public=verify('https://dataclean.cfang.com');break
   except Exception:
    if attempt==9:raise
    time.sleep(1)
  assert inspect(OLD_NAME)['State']['StartedAt']==old['State']['StartedAt']
  assert inspect('clean-role-review-prod-worker-1')['State']['Running']
  tmp=ROOT/'current-v023';tmp.symlink_to(R);os.replace(tmp,ROOT/'current')
 except Exception:
  config(before);raise
 result={'version':'0.2.23','container':NEW,'image':inspect(NEW)['Image'],'oldTasksRetainedInUninterruptedProcess':True,'rollback':'0.2.22','workerUnchanged':True,'candidate':candidate,'public':public,'schema':'0008_review_memory','cloudSmoke':json.loads(result.strip().splitlines()[-1])}
 (R/'publication.json').write_text(json.dumps(result,ensure_ascii=False,indent=2));print(json.dumps(result,ensure_ascii=False))
