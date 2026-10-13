import json,subprocess,urllib.request,hashlib,shutil,io,zipfile
from pathlib import Path
ROOT=Path('/srv/xiaoniu/beijing/clean');R=ROOT/'releases/v0.2.22-20261013-role-bulk'
def inspect(n):return json.loads(subprocess.check_output(['docker','inspect',n]))[0]
main=inspect('clean-role-bulk-prod-app-1');worker=inspect('clean-role-review-prod-worker-1');old=inspect('clean-role-review-prod-app-1')
assert main['State']['Running'] and main['State']['Health']['Status']=='healthy' and main['RestartCount']==0
assert worker['State']['Running'] and worker['RestartCount']==0 and not old['State']['Running'] and old['HostConfig']['RestartPolicy']['Name']=='no'
assert (ROOT/'current').resolve()==R
assert inspect('housing-cleaner:v0.2.21-role-review-final-oss')['Id']==worker['Image']
worker_file=Path(next(m['Source'] for m in worker['Mounts'] if m['Destination']=='/app/backend/phone_worker.py'));assert worker_file.is_file()
assert subprocess.check_output(['docker','exec',worker['Name'],'sha256sum','/app/backend/phone_worker.py'],text=True).split()[0]==hashlib.sha256(worker_file.read_bytes()).hexdigest()
e=dict(x.split('=',1) for x in main['Config']['Env'] if '=' in x);base='https://dataclean.cfang.com'
def req(path,body=None,cookie=None):return urllib.request.urlopen(urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json',**({'Cookie':cookie} if cookie else {})}),timeout=30)
with req('/healthz') as f:assert json.load(f)=={'ok':True}
with req('/openapi.json') as f:assert json.load(f)['info']['version']=='0.2.22'
with req('/api/auth/login',{'username':e.get('ADMIN_USERNAME','admin'),'password':e['ADMIN_INITIAL_PASSWORD']}) as f:
 assert 'Secure' in f.headers['Set-Cookie'] and 'HttpOnly' in f.headers['Set-Cookie'];cookie=f.headers['Set-Cookie'].split(';',1)[0]
try:
 def get(p):
  with req(p,cookie=cookie) as f:return json.load(f)
 status=get('/api/status');assert status['tasks']>=2
 b=get('/api/tasks/0850d68c4b38/building-review');assert b['manualReviewComplete'] and len(b['reviews'])==82 and b['workflow']['sheetResult']['rows']==1000
 assert get('/api/tasks/c4dd5ed24f96/mapping')['state']=='idle'
 assert 'groups' in get('/api/tasks/0850d68c4b38/roles?roles=%E5%BD%95%E5%85%A5&roles=%E7%BB%B4%E6%8A%A4')
 assert isinstance(get('/api/personnel/groups')['items'],list)
 with req('/api/reports/17/download',cookie=cookie) as f:payload=f.read()
 assert hashlib.sha256(payload).hexdigest()=='c67801e5fa5aedeede81190e66c32232e06fa5050e6f596a1aecc4a8d0407ff3'
finally:req('/api/auth/logout',{},cookie).close()
logs=subprocess.run(['docker','logs','--tail','200',main['Name']],capture_output=True,text=True)
assert not any(x in logs.stderr for x in ['Traceback (most recent call last)','ERROR:'])
result={'version':'0.2.22','currentImage':main['Image'],'publicBusinessReadbackAfterCleanup':True,'migratedTasks':2,
 'preservedRows':1000,'preservedBuildingReviews':82,'report17Unchanged':True,'workerUnchangedAndRunning':True,
 'oldMainStoppedAndAutoRestartDisabled':True,'rollback':'0.2.21','rollbackImageAndWorkerFilesPresent':True,
 'disk':shutil.disk_usage(ROOT)._asdict(),'availableMemoryKiB':int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:'))),
 'runningCleanContainers':subprocess.check_output(['docker','ps','--filter','name=clean-','--format','{{.Names}}'],text=True).splitlines(),
 'retainedImageTags':subprocess.check_output(['docker','images','housing-cleaner','--format','{{.Repository}}:{{.Tag}}'],text=True).splitlines()}
(R/'final-verification.json').write_text(json.dumps(result,indent=2));print(json.dumps({'publication':json.loads((R/'publication.json').read_text()),'migration':json.loads((R/'migration-evidence.json').read_text()),'cleanup':json.loads((R/'cleanup-result.json').read_text()),'final':result}))
