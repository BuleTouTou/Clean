"""Remove only retired Clean HTTP/build resources, retaining live tasks and worker."""
from pathlib import Path
import subprocess,json,shutil,gzip,hashlib,urllib.request,importlib.util
ROOT=Path('/srv/xiaoniu/beijing/clean');R=ROOT/'releases/v0.2.23-20261016-review-memory'
NEW='clean-review-memory-prod-app-1';OLD='clean-role-bulk-prod-app-1';WORKER='clean-role-review-prod-worker-1';RETIRED='clean-role-review-prod-app-1'
def out(*a):return subprocess.check_output(a,text=True).strip()
def inspect(n):return json.loads(out('docker','inspect',n))[0]
assert (ROOT/'current').resolve()==R and (R/'publication.json').is_file()
publication=json.loads((R/'publication.json').read_text())
assert inspect(NEW)['State']['Running'] and inspect(OLD)['State']['Running'] and inspect(WORKER)['State']['Running']
old_start=inspect(OLD)['State']['StartedAt'];worker_start=inspect(WORKER)['State']['StartedAt']
with urllib.request.urlopen('https://dataclean.cfang.com/openapi.json',timeout=30) as f:assert json.load(f)['info']['version']=='0.2.23'
allc=json.loads(out('docker','inspect',*out('docker','ps','-aq').split()))
nginx=subprocess.run(['docker','exec','xiaoniu-shared-https','nginx','-T'],capture_output=True,text=True,check=True).stdout
assert 'proxy_pass http://127.0.0.1:18773;' in nginx and 'proxy_pass http://127.0.0.1:18771;' not in nginx
before=shutil.disk_usage(ROOT)._asdict();removed=[];removed_bytes=0;retained=[]
retired=[d for d in allc if d['Name']=='/'+RETIRED]
if retired:
 d=retired[0];assert not d['State']['Running']
 assert not any(RETIRED in e for ct in allc if ct['Name']!=d['Name'] for e in ct['Config']['Env'])
 archive=R/'retired-container-audit';archive.mkdir(mode=0o700,exist_ok=True)
 p=archive/(RETIRED+'.json');p.write_text(json.dumps(d));p.chmod(0o600)
 logs=subprocess.run(['docker','logs','--timestamps',RETIRED],capture_output=True)
 p=archive/(RETIRED+'.log.gz')
 with gzip.open(p,'wb') as f:f.write(logs.stdout+logs.stderr)
 p.chmod(0o600)
 subprocess.run(['docker','rm',RETIRED],check=True,capture_output=True);removed.append('container:'+RETIRED)
# Keep v0.2.21 image: it is still used by the independent worker.
assert inspect(WORKER)['Image']==inspect('housing-cleaner:v0.2.21-role-review-final-oss')['Id']
assert inspect(OLD)['Image']==inspect('housing-cleaner:v0.2.22-role-bulk-oss')['Id']
assert (ROOT/'releases/v0.2.22-20261013-role-bulk/.env.production').is_file()
assert (ROOT/'releases/v0.2.22-20261013-role-bulk/compose.release.json').is_file()
mounts=[Path(m['Source']) for d in allc if d['Name']!='/'+RETIRED for m in d['Mounts']]
paths=[R/'build',Path('/tmp/clean-v023-release.tar.gz'),Path('/tmp/clean-v023-release-r2.tar.gz'),Path('/tmp/clean-v023-preflight.py')]
# v0.2.21 is no longer the HTTP rollback; retain its image and audit/configuration.
previous=ROOT/'releases/v0.2.21-20261012-role-review'
paths += [previous/n for n in ('build','backend','frontend','dist','clean-image.tar','image.tar','release.tar.gz','payload.tar.gz')]
for p in paths:
 if not p.exists() or p.is_symlink():continue
 if p!=R/'build':assert not any(p==m or p in m.parents or m in p.parents for m in mounts),'Referenced resource: '+str(p)
 else:
  assert '/release/build' not in str(inspect(NEW)['Config']['Cmd'])
  assert (R/'manifest.json').is_file()
 if p.is_dir() and p!=R/'build' and any(v.is_file() and (v.suffix.lower() in {'.db','.sqlite','.sqlite3','.xlsx','.xls','.csv','.pem','.key'} or v.name.startswith('.env')) for v in p.rglob('*')):
  retained.append({'path':str(p),'reason':'contains data or configuration; retained'});continue
 size=sum(v.stat().st_size for v in p.rglob('*') if v.is_file()) if p.is_dir() else p.stat().st_size
 if p.is_dir():shutil.rmtree(p)
 else:p.unlink()
 removed.append(str(p));removed_bytes+=size
# Remove the known rejected first candidate only if Docker has no consumer.
rejected='sha256:7ad94639e7660c64d61f0885a5280c9fcddfd81ab5da590bdb4e2726cffe3488'
refs={d['Image'] for d in json.loads(out('docker','inspect',*out('docker','ps','-aq').split()))}
if rejected not in refs:
 d=subprocess.run(['docker','image','inspect',rejected],capture_output=True,text=True)
 if d.returncode==0 and not json.loads(d.stdout)[0].get('RepoTags'):
  result=subprocess.run(['docker','rmi',rejected],capture_output=True,text=True)
  if result.returncode==0:removed.append('image:'+rejected)
# A healthy process alone is insufficient: repeat actual authenticated business reads.
spec=importlib.util.spec_from_file_location('release_verify',R/'deploy.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
public=module.verify('https://dataclean.cfang.com')
assert inspect(NEW)['State']['Health']['Status']=='healthy'
assert inspect(OLD)['State']['StartedAt']==old_start and inspect(WORKER)['State']['StartedAt']==worker_start
assert not out('docker','ps','-aq','--filter','name=^/clean-memory-verify-db$')
assert inspect('housing-cleaner:v0.2.22-role-bulk-oss')['Id']==inspect(OLD)['Image']
result={'removed':removed,'retained':retained,'removedBuildAndPackageBytes':removed_bytes,'diskBefore':before,'diskAfter':shutil.disk_usage(ROOT)._asdict(),'rollback':'0.2.22','oldTasksServiceStillRunning':True,'workerUnchanged':True,'publicBusinessReadsAfterCleanup':public,'temporaryDatabaseRemoved':True,'resourceIssue':'Docker predefined network address pools are full; test used no network and other projects were not changed'}
(R/'cleanup-result.json').write_text(json.dumps(result,indent=2));print(json.dumps(result))
