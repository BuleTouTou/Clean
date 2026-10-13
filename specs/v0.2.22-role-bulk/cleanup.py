"""Clean only verified retired Clean containers/tags and reproducible build files."""
from pathlib import Path
import subprocess,json,shutil,os,gzip,urllib.request
ROOT=Path('/srv/xiaoniu/beijing/clean');R=ROOT/'releases/v0.2.22-20261013-role-bulk'
PREVIOUS=ROOT/'releases/v0.2.21-20261012-role-review'
KEEP={'housing-cleaner:v0.2.22-role-bulk-oss','housing-cleaner:v0.2.21-role-review-final-oss'}
OLD=['clean-prod-app-1','clean-dictionary-prod-app-1','clean-unit-prod-app-1','clean-role-prod-app-1','clean-unit-auto-prod-app-1','clean-phase-prefix-prod-app-1']
MAIN='clean-role-review-prod-app-1';NEW='clean-role-bulk-prod-app-1';GATE='xiaoniu-shared-https'
def out(*a):return subprocess.check_output(a,text=True).strip()
def inspect(n):return json.loads(out('docker','inspect',n))[0]
def disk():return shutil.disk_usage(ROOT)._asdict()
assert (ROOT/'current').resolve()==R and (R/'publication.json').is_file()
with urllib.request.urlopen('https://dataclean.cfang.com/openapi.json',timeout=30) as f:assert json.load(f)['info']['version']=='0.2.22'
assert inspect(NEW)['State']['Running'] and inspect('clean-role-review-prod-worker-1')['State']['Running']
allc=json.loads(out('docker','inspect',*out('docker','ps','-aq').split()))
for d in allc:
 if not d['State']['Running'] or d['Name']=='/'+MAIN:continue
 assert not any('clean-role-review-prod-app-1' in e or ':18771' in e for e in d['Config']['Env']),d['Name']
nginx=subprocess.run(['docker','exec',GATE,'nginx','-T'],capture_output=True,text=True,check=True).stdout
assert 'proxy_pass http://127.0.0.1:18772;' in nginx and 'proxy_pass http://127.0.0.1:18771;' not in nginx
before=disk();available_before=int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')))
old_memory=out('docker','stats','--no-stream','--format','{{.MemUsage}}',MAIN)
archive=R/'retired-container-audit';archive.mkdir(mode=0o700,exist_ok=True)
for n in OLD+[MAIN]:
 d=inspect(n)
 if n in OLD:assert not d['State']['Running']
 # Preserve inspection/configuration and historical logs before removal.
 meta=archive/(n+'.json');meta.write_text(json.dumps(d));meta.chmod(0o600)
 logs=subprocess.run(['docker','logs','--timestamps',n],capture_output=True)
 with gzip.open(archive/(n+'.log.gz'),'wb') as f:f.write(logs.stdout+logs.stderr)
 subprocess.run(['docker','update','--restart=no',n],check=True,capture_output=True)
subprocess.run(['docker','stop','--time','30',MAIN],check=True,capture_output=True)
assert not inspect(MAIN)['State']['Running']
# Retain the immediate previous container, image, complete release and configuration.
for n in OLD:subprocess.run(['docker','rm',n],check=True,capture_output=True)
refs={d['Image'] for d in json.loads(out('docker','inspect',*out('docker','ps','-aq').split()))}
tags=out('docker','images','housing-cleaner','--format','{{.Repository}}:{{.Tag}}').splitlines()
removed_tags=[];retained=[]
for tag in tags:
 if tag in KEEP or '<none>' in tag:continue
 iid=inspect(tag)['Id']
 if iid in refs:retained.append({'tag':tag,'reason':'referenced by retained container'});continue
 result=subprocess.run(['docker','rmi',tag],capture_output=True,text=True)
 if result.returncode==0:removed_tags.append(tag)
 else:retained.append({'tag':tag,'reason':'Docker retained dependency; no force removal'})
mounts=[Path(m['Source']) for d in allc for m in d['Mounts']]
# These are disposable images/packages/code copies. Configuration, backups,
# reports, logs, dictionaries and unknown files are intentionally outside the list.
build_names={'clean-image.tar','clean-image-r2.tar','image.tar','payload.tar.gz','release.tar.gz','candidate-patch.tar.gz',
             'dist','._dist','old-dist','backend','frontend','build','__pycache__'}
removed_paths=[];build_bytes=0
for folder in (ROOT/'releases').iterdir():
 if folder in (R,PREVIOUS) or not folder.is_dir() or folder.is_symlink():continue
 for path in folder.iterdir():
  if path.name not in build_names or path.is_symlink():continue
  assert not any(path==m or path in m.parents or m in path.parents for m in mounts),'Mounted resource'
  size=sum(p.stat().st_size for p in path.rglob('*') if p.is_file()) if path.is_dir() else path.stat().st_size
  if path.is_dir():shutil.rmtree(path)
  else:path.unlink()
  build_bytes+=size;removed_paths.append(str(path.relative_to(ROOT)))
tmp=Path('/tmp/clean-v0222-role-bulk.tar.gz')
if tmp.is_file():tmp.unlink()
assert inspect('housing-cleaner:v0.2.21-role-review-final-oss')['Id']=='sha256:8c38884fda19f496b3079b55bb90c84ad2d58b56d596a097d8f49b428783f882'
assert (PREVIOUS/'compose.release.json').is_file() and (PREVIOUS/'.env.production').is_file()
assert inspect(NEW)['State']['Running'] and inspect('clean-role-review-prod-worker-1')['State']['Running']
with urllib.request.urlopen('https://dataclean.cfang.com/healthz',timeout=30) as f:assert json.load(f)=={'ok':True}
after=disk();available_after=int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')))
result={'stoppedPreviousMain':MAIN,'previousMainMemoryBefore':old_memory,'removedContainers':OLD,'removedImageTags':removed_tags,
 'retainedTags':retained,'removedBuildPaths':removed_paths,'removedBuildFileBytes':build_bytes,'diskBefore':before,'diskAfter':after,
 'diskFreeDeltaBytes':after['free']-before['free'],'memAvailableBeforeKiB':available_before,'memAvailableAfterKiB':available_after,
 'rollbackVersion':'0.2.21','rollbackImageAndConfigVerified':True,'singleMainAndExistingWorker':True,'productionHealthAfterCleanup':True}
(R/'cleanup-result.json').write_text(json.dumps(result,indent=2));print(json.dumps(result))
